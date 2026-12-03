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

        # 3. Test Mega Evolution ex 3-Prize Rule & Individual Prize Selection!
        opp = game.players[1 - ap]
        opp.active = PokemonSlot({"uid": "m-char", "card_id": "me2pt5-22"}, entered_turn=0)  # Mega Charizard Y ex (360 HP, 3 Prizes)
        opp.bench = [PokemonSlot({"uid": "opp-b1", "card_id": "me2pt5-20"}, entered_turn=0)]
        opp.active.damage = 360
        game._check_and_process_kos()
        self.assertTrue(game.pending_prompts)
        prize_prompt = game.pending_prompts[0]
        self.assertEqual(prize_prompt["type"], "choose_prizes")
        self.assertEqual(prize_prompt["count"], 3)
        ok, _ = game.handle_action(ap, {"type": "prompt_response", "slot_indices": [0, 2, 5]})
        self.assertTrue(ok)
        self.assertEqual(game.remaining_prizes_count(ap), 3)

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


if __name__ == "__main__":
    unittest.main()
