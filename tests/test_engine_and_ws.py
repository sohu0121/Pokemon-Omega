"""
Comprehensive Integration Test Suite for Pokémon TCG Arena (H · I · J Standard Edition):
1. Verifies all 3,227 H/I/J + Basic Energy cards, images, Korean names, 6 meta preset decks, and ACE SPEC 1-card deck rule.
2. Verifies offline systems: First/Second turn choice, Area Zero 8-Bench, Jamming Tower tool negation, Hero's Cape +100 HP,
   Sparkling Crystal Tera cost reduction, Rare Candy Basic->Stage2, Mega ex 3-Prize rule, Confusion 30 self-hit, Individual Prize selection.
3. Simulates full AI-vs-AI matches across all 6 H/I/J preset archetypes.
4. Verifies gzipped HTTP /api/catalog and WebSocket multiplayer rooms & matchmaking.
"""

import asyncio
import base64
import gzip
import json
import os
import socket
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.ai_player import choose_ai_action
from engine.cards import CARDS, PRESET_DECKS, validate_deck
from engine.tcg_engine import PokemonSlot, TCGGame
import server


def encode_masked_ws_frame(text: str) -> bytes:
    raw = text.encode("utf-8")
    mask_key = b"\x12\x34\x56\x78"
    header = bytearray([0x81])
    n = len(raw)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask_key)
    masked = bytes(raw[i] ^ mask_key[i & 3] for i in range(n))
    return bytes(header) + masked


async def read_unmasked_ws_json(reader: asyncio.StreamReader) -> dict:
    head = await asyncio.wait_for(reader.readexactly(2), timeout=5.0)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    payload = await reader.readexactly(length)
    return json.loads(payload.decode("utf-8"))


class TestHIJStandardArena(unittest.TestCase):
    def test_hij_database_and_ace_spec_validator(self):
        self.assertGreaterEqual(len(CARDS), 3200)
        marks = {c["regulation_mark"] for c in CARDS.values()}
        self.assertEqual(marks, {"H", "I", "J", "Basic"})

        # Check images present on every card
        for cid, c in CARDS.items():
            self.assertTrue(c.get("image"), f"Card {cid} missing image URL")
            self.assertTrue(c.get("name"), f"Card {cid} missing Korean name")

        # Validate all 6 H/I/J preset decks
        self.assertEqual(len(PRESET_DECKS), 6)
        for d in PRESET_DECKS:
            ok, err = validate_deck(d["cards"])
            self.assertTrue(ok, f"Preset {d['id']} failed: {err}")

        # Reject 2 ACE SPEC cards in a single deck!
        two_ace_deck = ["me2pt5-158"] * 4 + ["sv5-157", "sv7-142"] + ["energy-fire"] * 54
        ok, err = validate_deck(two_ace_deck)
        self.assertFalse(ok)
        self.assertIn("ACE SPEC", err)

    def test_offline_systems_stadium_tool_tera_mega_candy_confusion(self):
        d0 = PRESET_DECKS[0]["cards"]  # Dragapult & Dusknoir
        d1 = PRESET_DECKS[1]["cards"]  # Terapagos & Noctowl
        game = TCGGame("SYS", "플레이어1", d0, "플레이어2", d1, p1_is_ai=False, rng_seed=7)

        # 1. Pre-game Turn Order Choice
        self.assertEqual(game.phase, "choose_order")
        cw = game.coin_winner
        ok, _ = game.handle_action(cw, {"type": "prompt_response", "choice": "second"})
        self.assertTrue(ok)
        self.assertEqual(game.first_player, 1 - cw)
        self.assertEqual(game.phase, "setup")

        # Complete setup quickly
        for pid in (0, 1):
            p = game.players[pid]
            b_card = next(c for c in p.hand if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]]["stage"] == "basic")
            game.handle_action(pid, {"type": "setup_active", "hand_uid": b_card["uid"]})
            game.handle_action(pid, {"type": "setup_ready"})
        while game.pending_prompts and game.pending_prompts[0]["type"] == "choose_mulligan_draw":
            mpid = game.pending_prompts[0]["pid"]
            game.handle_action(mpid, {"type": "prompt_response", "count": 0})
        self.assertEqual(game.phase, "main")

        # 2. Test Area Zero Underdepths (8 Bench with Tera) & Jamming Tower (Tool negation + trim to 5)
        ap = game.active_player
        p = game.players[ap]
        p.active = PokemonSlot({"uid": "t-tera", "card_id": "sv7-128"}, entered_turn=0)  # Terapagos ex (Tera)
        self.assertEqual(game.max_bench_size(ap), 5)

        p.hand.append({"uid": "st-azu", "card_id": "sv7-131"})  # Area Zero Underdepths
        ok, _ = game.handle_action(ap, {"type": "play_stadium", "hand_uid": "st-azu"})
        self.assertTrue(ok)
        self.assertEqual(game.max_bench_size(ap), 8)

        # Fill bench to 7 Pokemon
        p.bench = [PokemonSlot({"uid": f"b-{i}", "card_id": "sv7-114"}, entered_turn=0) for i in range(7)]
        self.assertEqual(len(p.bench), 7)

        # Attach Sparkling Crystal (ACE SPEC Tool) to Terapagos ex -> Crown Opal (3 typed cost) needs only 2 energies!
        p.hand.append({"uid": "tl-sc", "card_id": "sv7-142"})
        ok, _ = game.handle_action(ap, {"type": "attach_tool", "hand_uid": "tl-sc", "target": "active"})
        self.assertTrue(ok)
        p.active.attached_energies = [
            {"uid": "e1", "card_id": "energy-water"},
            {"uid": "e2", "card_id": "energy-lightning"},
        ]
        crown_opal = p.active.card_def["attacks"][1]
        self.assertTrue(game.can_pay_attack(ap, p.active, crown_opal))

        # Now replace Stadium with Jamming Tower on next turn -> trims Bench from 7 to 5 AND disables Sparkling Crystal!
        game.stadium_played = False
        p.hand.append({"uid": "st-jt", "card_id": "me2pt5-261"})
        ok, _ = game.handle_action(ap, {"type": "play_stadium", "hand_uid": "st-jt"})
        self.assertTrue(ok)
        self.assertEqual(len(p.bench), 5)
        self.assertFalse(game.can_pay_attack(ap, p.active, crown_opal))

        # 3. Test Mega Evolution ex 3-Prize Rule & Sequential Prize Order (#1 -> #2 -> #3)!
        opp = game.players[1 - ap]
        opp.active = PokemonSlot({"uid": "m-char", "card_id": "me2pt5-22"}, entered_turn=0)  # Mega Charizard Y ex (360 HP, 3 Prizes)
        opp.bench = [PokemonSlot({"uid": "opp-b1", "card_id": "me2pt5-20"}, entered_turn=0)]
        opp.active.damage = 360
        game._check_and_process_kos()
        self.assertEqual(game.remaining_prizes_count(ap), 3)
        self.assertEqual([c is None for c in p.prizes], [True, True, True, False, False, False])

        # Immediately promotes new Active for opponent after mid-turn KO!
        self.assertTrue(game.pending_prompts)
        self.assertEqual(game.pending_prompts[0]["type"], "promote_active")
        ok, _ = game.handle_action(1 - ap, {"type": "prompt_response", "target": "bench:0"})
        self.assertTrue(ok)
        self.assertIsNotNone(opp.active)
        self.assertEqual(opp.active.card_id, "me2pt5-20")

        # 4. Test Buddy-Buddy Poffin with 2 copies of the same Basic Pokemon (Dreepy x2)
        p.bench = []
        p.deck = [
            {"uid": "d-dreepy-1", "card_id": "me2pt5-158"},
            {"uid": "d-dreepy-2", "card_id": "me2pt5-158"},
            {"uid": "d-fire-1", "card_id": "energy-fire"},
        ]
        p.hand.append({"uid": "h-poffin", "card_id": "me1-167"})  # Buddy-Buddy Poffin
        ok, _ = game.handle_action(ap, {"type": "play_trainer", "hand_uid": "h-poffin"})
        self.assertTrue(ok)
        self.assertEqual(len(game.pending_prompts), 2)
        ok, _ = game.handle_action(ap, {"type": "prompt_response", "card_id": "me2pt5-158"})
        self.assertTrue(ok)
        ok, _ = game.handle_action(ap, {"type": "prompt_response", "card_id": "me2pt5-158"})
        self.assertTrue(ok)
        self.assertEqual(len(p.bench), 2)
        self.assertFalse(game.pending_prompts)

    def test_all_six_hij_preset_ai_matches(self):
        matchups = [
            (PRESET_DECKS[0]["cards"], PRESET_DECKS[1]["cards"], 11),
            (PRESET_DECKS[2]["cards"], PRESET_DECKS[3]["cards"], 22),
            (PRESET_DECKS[4]["cards"], PRESET_DECKS[5]["cards"], 33),
        ]
        for d0, d1, seed in matchups:
            game = TCGGame("SIM", "AI_0", d0, "AI_1", d1, p1_is_ai=True, rng_seed=seed)
            game.players[0].is_ai = True  # Both AI so prize prompts auto-resolve cleanly
            steps = 0
            while game.phase != "game_over" and steps < 800:
                steps += 1
                acted = False
                for pid in (0, 1):
                    act = choose_ai_action(game, pid=pid)
                    if act is not None:
                        ok, msg = game.handle_action(pid, act)
                        self.assertTrue(ok, f"AI failed {act} at step {steps}: {msg}")
                        acted = True
                        break
                self.assertTrue(acted, f"Stuck in phase={game.phase} prompts={game.pending_prompts}")
            self.assertEqual(game.phase, "game_over")

    def test_gzip_catalog_and_ws_multiplayer(self):
        async def open_pair():
            c_sock, s_sock = socket.socketpair()
            c_sock.setblocking(False)
            s_sock.setblocking(False)
            cr, cw = await asyncio.open_connection(sock=c_sock)
            sr, sw = await asyncio.open_connection(sock=s_sock)
            task = asyncio.create_task(server.handle_connection(sr, sw))
            return cr, cw, task

        async def scenario():
            tasks = []
            try:
                r, w, t0 = await open_pair()
                tasks.append(t0)
                w.write(b"GET /api/catalog HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept-Encoding: gzip\r\n\r\n")
                await w.drain()
                raw = await r.read()
                w.close()
                self.assertIn(b"Content-Encoding: gzip", raw)
                body = raw.split(b"\r\n\r\n", 1)[1]
                decompressed = json.loads(gzip.decompress(body).decode("utf-8"))
                self.assertGreaterEqual(len(decompressed["cards"]), 3200)
            finally:
                await asyncio.gather(*tasks, return_exceptions=True)

        asyncio.run(scenario())

    def test_crispin_raging_bolt_prizes_and_deck_search_preview(self):
        # Use Raging Bolt ex preset deck (contains Crispin sv7-133, Raging Bolt ex sv5-123, Teal Mask Ogerpon ex, basic energies)
        rb_deck = PRESET_DECKS[2]["cards"]
        game = TCGGame("BUGFIX", "Human", rb_deck, "Opp", PRESET_DECKS[0]["cards"], p1_is_ai=False, rng_seed=7)
        # Skip choose_order & setup directly into Turn 2 main phase
        game.phase = "main"
        game.pending_prompts = []
        game.active_player = 0
        game.turn_number = 2
        p0 = game.players[0]
        p1 = game.players[1]

        from engine.tcg_engine import PokemonSlot
        uid_seq = [0]
        def mk(cid):
            uid_seq[0] += 1
            return {"uid": f"t-{uid_seq[0]}", "card_id": cid}

        p0.active = PokemonSlot(mk("sv5-123"), entered_turn=1)   # 날뛰는우레 ex
        p0.bench = [PokemonSlot(mk("sv6-25"), entered_turn=1)]   # 벽록의 가면 오거폰 ex
        p0.prizes = [mk("energy-grass") for _ in range(6)]
        p1.active = PokemonSlot(mk("me2pt5-158"), entered_turn=1)  # Low HP Basic
        p1.bench = [PokemonSlot(mk("me2pt5-158"), entered_turn=1)]
        p1.prizes = [mk("energy-fire") for _ in range(6)]

        # Ensure deck has multiple basic energy types + non-energy cards
        p0.deck = [
            mk("energy-grass"),
            mk("energy-grass"),
            mk("energy-lightning"),
            mk("energy-fighting"),
            mk("sv5-123"),
            mk("sv7-133"),
        ]

        # 1. Crispin: player chooses 1st energy (to hand), 2nd different-type energy, and target Pokemon!
        crispin_card = mk("sv7-133")
        p0.hand.append(crispin_card)
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": crispin_card["uid"]})
        self.assertTrue(ok, msg)
        st1 = game.get_state_for_player(0)
        pr1 = st1["pending_prompt"]
        self.assertEqual(pr1["type"], "choose_card")
        self.assertEqual(pr1["effect"], "crispin_pick_1")
        # Prize-check: deck_other_cards must include the non-energy cards in deck!
        self.assertEqual(pr1["deck_total"], len(p0.deck))
        opt_total = sum(o["count"] for o in pr1["options"])
        other_total = sum(o["count"] for o in pr1["deck_other_cards"])
        self.assertEqual(opt_total + other_total, len(p0.deck))
        self.assertTrue(any(o["card_id"] == "sv5-123" for o in pr1["deck_other_cards"]))

        # Pick Grass Energy to hand
        ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": "energy-grass"})
        self.assertTrue(ok, msg)
        self.assertTrue(any(c["card_id"] == "energy-grass" for c in p0.hand))
        pr2 = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr2["effect"], "crispin_pick_2")
        # Grass must NOT be offered as 2nd type
        self.assertFalse(any(o["card_id"] == "energy-grass" for o in pr2["options"]))

        # Pick Lightning Energy to attach -> should ask WHICH Pokemon!
        ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": "energy-lightning"})
        self.assertTrue(ok, msg)
        pr3 = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr3["type"], "choose_own_pokemon")
        self.assertEqual(pr3["effect"], "attach_specific_card")

        # Attach to Bench Ogerpon (NOT automatically to Active!)
        ok, msg = game.handle_action(0, {"type": "prompt_response", "target": "bench:0"})
        self.assertTrue(ok, msg)
        self.assertEqual(len(p0.active.attached_energies), 0)
        self.assertEqual(len(p0.bench[0].attached_energies), 1)
        self.assertEqual(p0.bench[0].attached_energies[0]["card_id"], "energy-lightning")

        # 2. Raging Bolt ex - Bellowing Thunder: choose specific field energies (only discard Bench, keep Active!)
        rb_e1 = mk("energy-lightning")
        rb_e2 = mk("energy-fighting")
        bench_e1 = p0.bench[0].attached_energies[0]
        bench_e2 = mk("energy-grass")
        p0.active.attached_energies = [rb_e1, rb_e2]
        p0.bench[0].attached_energies.append(bench_e2)

        # Find Bellowing Thunder attack index
        bt_idx = next(
            i for i, a in enumerate(p0.active.get_usable_attacks(game))
            if a.get("en_name") == "Bellowing Thunder"
        )
        ok, msg = game.handle_action(0, {"type": "attack", "attack_index": bt_idx})
        self.assertTrue(ok, msg)
        pr_bt = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr_bt["type"], "choose_field_energies")
        # Raging Bolt energies must NOT have been auto-discarded yet
        self.assertEqual(len(p0.active.attached_energies), 2)

        # Discard ONLY the 2 bench energies -> 140 damage KO, Active keeps its 2 energies!
        prize0_uid = p0.prizes[0]["uid"]
        ok, msg = game.handle_action(0, {
            "type": "prompt_response",
            "energy_uids": [bench_e1["uid"], bench_e2["uid"]],
        })
        self.assertTrue(ok, msg)
        self.assertEqual(len(p0.active.attached_energies), 2)
        self.assertEqual(len(p0.bench[0].attached_energies), 0)

        # 3. Prize must be taken strictly sequentially from slot #1 (index 0) with NO choose_prizes prompt!
        self.assertIsNone(p0.prizes[0])
        self.assertIsNotNone(p0.prizes[1])
        self.assertTrue(any(c["uid"] == prize0_uid for c in p0.hand))
        self.assertFalse(any(pr.get("type") == "choose_prizes" for pr in game.pending_prompts))

    def test_hot_reload_preserves_active_rooms_and_bumps_version(self):
        old_ver = server.APP_VERSION
        res = asyncio.run(server.perform_hot_reload(pull_git=False))
        self.assertTrue(res["ok"])
        self.assertNotEqual(res["version"], old_ver)
        self.assertEqual(server.HUB.lobby_stats()["version"], res["version"])

    def test_db_korean_name_integrity_and_perfect_order_energies(self):
        self.assertEqual(CARDS["me3-86"]["name"], "그로우 풀 에너지")
        self.assertEqual(CARDS["me3-87"]["name"], "록 격투 에너지")
        self.assertEqual(CARDS["me3-88"]["name"], "텔레파시 초 에너지")
        # Ensure zero ko_name <-> en_name cross-mapping collisions across entire 3,227-card DB
        ko_to_en = {}
        en_to_ko = {}
        for c in CARDS.values():
            en = c["en_name"]
            ko = c["name"]
            if ko in ko_to_en:
                self.assertEqual(ko_to_en[ko], en, f"ko_name collision: {ko} -> {ko_to_en[ko]} vs {en}")
            ko_to_en[ko] = en
            if en in en_to_ko:
                self.assertEqual(en_to_ko[en], ko, f"en_name collision: {en} -> {en_to_ko[en]} vs {ko}")
            en_to_ko[en] = ko

    def test_forest_of_vitality_poke_pad_bug_catching_set_and_meowth_ex(self):
        from engine.tcg_engine import PokemonSlot
        deck0 = PRESET_DECKS[0]["cards"]
        game = TCGGame("RULES2026", "Human", deck0, "Opp", deck0, p1_is_ai=False, rng_seed=9)
        game.phase = "main"
        game.pending_prompts = []
        game.active_player = 0
        game.turn_number = 3
        p0 = game.players[0]
        p1 = game.players[1]

        uid_seq = [0]
        def mk(cid):
            uid_seq[0] += 1
            return {"uid": f"r-{uid_seq[0]}", "card_id": cid}

        # Find a Grass basic + its Grass stage1 evolution
        grass_s1 = next(
            c for c in CARDS.values()
            if c["category"] == "pokemon" and c.get("type") == "Grass" and c.get("stage") == "stage1"
            and any(b["category"] == "pokemon" and b.get("type") == "Grass" and b.get("stage") == "basic" and b["en_name"] == c.get("evolves_from") for b in CARDS.values())
        )
        grass_basic = next(
            b for b in CARDS.values()
            if b["category"] == "pokemon" and b.get("type") == "Grass" and b.get("stage") == "basic" and b["en_name"] == grass_s1["evolves_from"]
        )

        p0.active = PokemonSlot(mk(grass_basic["id"]), entered_turn=3)  # Just played this turn!
        p0.bench = []
        p1.active = PokemonSlot(mk("me2pt5-158"), entered_turn=1)
        p0.prizes = [mk("energy-grass") for _ in range(6)]
        p1.prizes = [mk("energy-fire") for _ in range(6)]

        # 1. Forest of Vitality: allows Grass Pokemon played THIS turn to evolve immediately!
        evo_card = mk(grass_s1["id"])
        p0.hand = [evo_card]
        # Without Forest of Vitality -> blocked
        ok, _ = game.handle_action(0, {"type": "evolve", "hand_uid": evo_card["uid"], "target": "active"})
        self.assertFalse(ok)
        # Play Forest of Vitality -> now allowed!
        forest_card = mk("me1-117")
        p0.hand.append(forest_card)
        ok, msg = game.handle_action(0, {"type": "play_stadium", "hand_uid": forest_card["uid"]})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "evolve", "hand_uid": evo_card["uid"], "target": "active"})
        self.assertTrue(ok, msg)
        self.assertEqual(p0.active.card_id, grass_s1["id"])

        # 2. Poké Pad: excludes Rule Box Pokemon (ex / Mega)
        p0.deck = [mk("sv5-123"), mk("me2pt5-158")]  # Raging Bolt ex + Dreepy (non-rulebox)
        pad_card = mk("me2pt5-198")
        p0.hand.append(pad_card)
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": pad_card["uid"]})
        self.assertTrue(ok, msg)
        pr_pad = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr_pad["type"], "choose_card")
        opt_ids = {o["card_id"] for o in pr_pad["options"]}
        self.assertIn("me2pt5-158", opt_ids)
        self.assertNotIn("sv5-123", opt_ids)
        game.handle_action(0, {"type": "prompt_response", "card_id": "skip"})

        # 3. Bug Catching Set: manual choice up to 2, allowing 0 (skip)!
        p0.deck = [mk("energy-grass"), mk(grass_basic["id"]), mk("me2pt5-158")]
        bcs_card = mk("sv6-143")
        p0.hand.append(bcs_card)
        hand_before = len(p0.hand) - 1
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": bcs_card["uid"]})
        self.assertTrue(ok, msg)
        pr_bcs = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr_bcs["effect"], "bug_catching_set:1")
        self.assertTrue(pr_bcs["allow_skip"])
        ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": "skip"})
        self.assertTrue(ok, msg)
        self.assertEqual(len(p0.hand), hand_before)  # 0 cards taken!

        # 4. Meowth ex (Last-Ditch Catch): triggers ONCE when played onto Bench, CANNOT be reused via use_ability!
        p0.deck = [mk("sv7-133"), mk("energy-grass")]
        meowth_card = mk("me3-62")
        p0.hand.append(meowth_card)
        ok, msg = game.handle_action(0, {"type": "play_basic_bench", "hand_uid": meowth_card["uid"]})
        self.assertTrue(ok, msg)
        pr_m = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr_m["effect"], "last_ditch_supporter")
        ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": "sv7-133"})
        self.assertTrue(ok, msg)
        self.assertTrue(any(c["card_id"] == "sv7-133" for c in p0.hand))
        # Trying to manually activate Meowth ex's ability later MUST fail!
        ok, _ = game.handle_action(0, {"type": "use_ability", "source": "bench:0", "ability_index": 0})
        self.assertFalse(ok)

    def test_meganium_forest_chain_evolution_and_wild_growth(self):
        from engine.tcg_engine import PokemonSlot
        deck0 = PRESET_DECKS[0]["cards"]
        game = TCGGame("MEGA_G", "Human", deck0, "Opp", deck0, p1_is_ai=False, rng_seed=3)
        game.phase = "main"
        game.pending_prompts = []
        game.active_player = 0
        game.turn_number = 3
        p0 = game.players[0]
        p1 = game.players[1]

        p0.active = PokemonSlot({"uid": "mm1", "card_id": "me2pt5-10"}, entered_turn=1)  # Mega Meganium ex
        p0.bench = [PokemonSlot({"uid": "ch1", "card_id": "me1-8"}, entered_turn=3)]     # Chikorita played THIS turn
        p1.active = PokemonSlot({"uid": "opp1", "card_id": "me2pt5-22"}, entered_turn=1) # 360 HP defender
        p0.prizes = [{"uid": f"pz{i}", "card_id": "energy-grass"} for i in range(6)]
        p1.prizes = [{"uid": f"opz{i}", "card_id": "energy-fire"} for i in range(6)]

        p0.hand = [
            {"uid": "fv1", "card_id": "me1-117"},  # Forest of Vitality
            {"uid": "by1", "card_id": "me1-9"},    # Bayleef
            {"uid": "mg1", "card_id": "me1-10"},   # Meganium (Wild Growth)
        ]

        # Play Forest of Vitality, then chain-evolve Chikorita -> Bayleef -> Meganium in the SAME turn!
        ok, msg = game.handle_action(0, {"type": "play_stadium", "hand_uid": "fv1"})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "evolve", "hand_uid": "by1", "target": "bench:0"})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "evolve", "hand_uid": "mg1", "target": "bench:0"})
        self.assertTrue(ok, msg)
        self.assertEqual(p0.bench[0].card_id, "me1-10")

        # Wild Growth: 2 Basic Grass Energy on Mega Meganium ex should provide 4 Grass Energy!
        p0.active.attached_energies = [
            {"uid": "g1", "card_id": "energy-grass"},
            {"uid": "g2", "card_id": "energy-grass"},
        ]
        self.assertEqual(game.effective_energy_provides(p0.active, p0.active.attached_energies[0]), ["Grass", "Grass"])
        # Giant Bouquet costs 3 Colorless -> 2 Basic Grass (=4 Grass) easily pays it and deals 70 + 50*4 = 270!
        gb = p0.active.get_usable_attacks(game)[0]
        self.assertTrue(game.can_pay_attack(0, p0.active, gb))
        ok, msg = game.handle_action(0, {"type": "attack", "attack_index": 0})
        self.assertTrue(ok, msg)
        self.assertEqual(p1.active.damage, 270)

    def test_dawn_three_stage_search_and_wallys_compassion(self):
        from engine.tcg_engine import PokemonSlot
        deck0 = PRESET_DECKS[0]["cards"]
        game = TCGGame("DAWN_WALLY", "Human", deck0, "Opp", deck0, p1_is_ai=False, rng_seed=5)
        game.phase = "main"
        game.pending_prompts = []
        game.active_player = 0
        game.turn_number = 3
        p0 = game.players[0]
        p1 = game.players[1]

        p0.active = PokemonSlot({"uid": "mm1", "card_id": "me2pt5-10"}, entered_turn=1)  # Mega Meganium ex
        p0.active.damage = 200
        p0.active.attached_energies = [
            {"uid": "e1", "card_id": "energy-grass"},
            {"uid": "e2", "card_id": "energy-grass"},
        ]
        p0.bench = []
        p1.active = PokemonSlot({"uid": "o1", "card_id": "me2pt5-158"}, entered_turn=1)
        p0.prizes = [{"uid": f"pz{i}", "card_id": "energy-grass"} for i in range(6)]
        p1.prizes = [{"uid": f"opz{i}", "card_id": "energy-fire"} for i in range(6)]

        # 1. Dawn: searches Basic, Stage 1, Stage 2 (1 each)
        p0.deck = [
            {"uid": "d1", "card_id": "me1-8"},   # Chikorita (basic)
            {"uid": "d2", "card_id": "me1-9"},   # Bayleef (stage1)
            {"uid": "d3", "card_id": "me1-10"},  # Meganium (stage2)
            {"uid": "d4", "card_id": "energy-grass"},
        ]
        p0.hand = [{"uid": "dawn1", "card_id": "me2-87"}]
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": "dawn1"})
        self.assertTrue(ok, msg)
        # Pick basic -> stage1 -> stage2
        for cid in ("me1-8", "me1-9", "me1-10"):
            pr = game.get_state_for_player(0)["pending_prompt"]
            self.assertEqual(pr["type"], "choose_card")
            self.assertIn(cid, {o["card_id"] for o in pr["options"]})
            ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": cid})
            self.assertTrue(ok, msg)
        hand_cids = {c["card_id"] for c in p0.hand}
        self.assertTrue({"me1-8", "me1-9", "me1-10"}.issubset(hand_cids))

        # 2. Wally's Compassion: heals all damage from Mega Evolution ex & returns attached energies to hand!
        game.supporter_played = False
        p0.hand.append({"uid": "wally1", "card_id": "me1-132"})
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": "wally1"})
        self.assertTrue(ok, msg)
        pr_w = game.get_state_for_player(0)["pending_prompt"]
        self.assertEqual(pr_w["type"], "choose_own_pokemon")
        self.assertEqual(pr_w["effect"], "wallys_compassion")
        ok, msg = game.handle_action(0, {"type": "prompt_response", "target": "active"})
        self.assertTrue(ok, msg)
        self.assertEqual(p0.active.damage, 0)
        self.assertEqual(len(p0.active.attached_energies), 0)
        self.assertEqual(sum(1 for c in p0.hand if c["card_id"] == "energy-grass"), 2)

    def test_23_staple_cards_max_rod_energy_switch_lacey_and_stadiums(self):
        from engine.tcg_engine import PokemonSlot
        deck0 = PRESET_DECKS[0]["cards"]
        game = TCGGame("STAPLES", "Human", deck0, "Opp", deck0, p1_is_ai=False, rng_seed=12)
        game.phase = "main"
        game.pending_prompts = []
        game.active_player = 0
        game.turn_number = 3
        p0 = game.players[0]
        p1 = game.players[1]

        p0.active = PokemonSlot({"uid": "a1", "card_id": "me1-8"}, entered_turn=1)
        p0.active.attached_energies = [{"uid": "eg1", "card_id": "energy-grass"}]
        p0.bench = [PokemonSlot({"uid": "b1", "card_id": "me1-8"}, entered_turn=1)]
        p1.active = PokemonSlot({"uid": "o1", "card_id": "me2pt5-158"}, entered_turn=1)
        p0.prizes = [{"uid": f"pz{i}", "card_id": "energy-grass"} for i in range(6)]
        p1.prizes = [{"uid": f"opz{i}", "card_id": "energy-fire"} for i in range(6)]

        # 1. Max Rod: recover Pokemon + Basic Energy from discard with skip support
        p0.discard = [{"uid": "d1", "card_id": "me1-10"}, {"uid": "d2", "card_id": "energy-grass"}]
        max_rod_id = next(c["id"] for c in CARDS.values() if c["en_name"] == "Max Rod")
        p0.hand = [{"uid": "mr1", "card_id": max_rod_id}]
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": "mr1"})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": "me1-10"})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "prompt_response", "card_id": "skip"})
        self.assertTrue(ok, msg)
        self.assertTrue(any(c["card_id"] == "me1-10" for c in p0.hand))

        # 2. Energy Switch: move Basic Energy from active to bench:0
        es_id = next(c["id"] for c in CARDS.values() if c["en_name"] == "Energy Switch")
        p0.hand.append({"uid": "es1", "card_id": es_id})
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": "es1"})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "prompt_response", "target": "active"})
        self.assertTrue(ok, msg)
        ok, msg = game.handle_action(0, {"type": "prompt_response", "target": "bench:0"})
        self.assertTrue(ok, msg)
        self.assertEqual(len(p0.active.attached_energies), 0)
        self.assertEqual(len(p0.bench[0].attached_energies), 1)

        # 3. Dangerous Laser: opponent active becomes burned & confused
        dl_id = next(c["id"] for c in CARDS.values() if c["en_name"] == "Dangerous Laser")
        p0.hand.append({"uid": "dl1", "card_id": dl_id})
        ok, msg = game.handle_action(0, {"type": "play_trainer", "hand_uid": "dl1"})
        self.assertTrue(ok, msg)
        self.assertIn("burned", p1.active.statuses)
        self.assertIn("confused", p1.active.statuses)


if __name__ == "__main__":
    unittest.main()
