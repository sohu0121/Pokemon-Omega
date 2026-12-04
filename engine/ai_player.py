"""
Tactical AI Opponent for H / I / J Standard Pokémon TCG.
Handles coin-flip turn order choice, Mulligan draws, Stadiums, Pokémon Tools,
Rare Candy, H/I/J Abilities, Supporters, Items, and Mega/Tera/ex combat.
"""

from typing import Optional

from engine.cards import CARDS, can_rare_candy_evolve
from engine.effect_interpreter import can_play_supporter_first_turn
from engine.tcg_engine import PokemonSlot, TCGGame
from engine import effect_hooks as H


def _estimate_attack_score(game: TCGGame, pid: int, slot: PokemonSlot, atk: dict, defender: Optional[PokemonSlot]) -> int:
    en_name = atk.get("en_name", "")
    dmg = atk.get("damage", 0)
    me = game.players[pid]
    opp = game.players[1 - pid]

    if en_name == "Phantom Dive":
        dmg = 240
    elif en_name == "Bellowing Thunder":
        basics = sum(1 for sl in ([me.active] + me.bench) if sl for e in sl.attached_energies if CARDS[e["card_id"]]["subtype"] == "basic")
        dmg = 70 * min(basics, 5)
    elif en_name == "Inferno X":
        fires = sum(1 for sl in ([me.active] + me.bench) if sl for e in sl.attached_energies if "Fire" in game.effective_energy_provides(sl, e))
        dmg = 90 * min(fires, 4)
    elif en_name == "Explosion Y":
        dmg = 280 if len(slot.attached_energies) >= 3 else 0
    elif en_name == "Unified Beatdown":
        dmg = 30 * len(me.bench)
    elif en_name == "Crown Opal":
        dmg = 195
    elif en_name == "Myriad Leaf Shower":
        dmg = 30 + 30 * (len(slot.attached_energies) + (len(defender.attached_energies) if defender else 0))
    elif defender is not None:
        from engine import attack_engine
        try:
            dmg, nothing = attack_engine.estimate(game, pid, slot, defender, atk)
        except Exception:
            nothing = False
        if nothing:
            dmg = 0

    if dmg > 0 and defender:
        weak = H.weakness_of(game, defender, pid)
        if weak and weak in H.pokemon_types(game, slot):
            dmg *= H.weakness_multiplier(game, pid)

    score = dmg
    if defender and dmg >= defender.current_hp(game, 1 - pid) and dmg > 0:
        score += 500
    return score


def _best_playable_attack_index(game: TCGGame, pid: int, slot: PokemonSlot, defender: Optional[PokemonSlot]) -> Optional[int]:
    if slot.cant_attack_turn == game.turn_number:
        return None
    attacks = slot.get_usable_attacks(game)
    is_active = game.players[pid].active is slot
    best_idx = None
    best_score = -1
    for i, atk in enumerate(attacks):
        if slot.blocked_attack_turn == game.turn_number and slot.blocked_attack_name == atk.get("en_name"):
            continue
        if not game.can_pay_attack(pid, slot, atk):
            continue
        if is_active and (H.attack_blocked_reason(game, pid, slot, atk)
                          or (game.turn_number == 1 and not H.can_attack_first_turn(game, pid, slot, atk))):
            continue
        sc = _estimate_attack_score(game, pid, slot, atk, defender)
        if sc == 0 and "draw" in atk.get("en_text", "").lower():
            sc = 25
        if sc > best_score:
            best_score = sc
            best_idx = i
    return best_idx


def choose_ai_action(game: TCGGame, pid: int = 1) -> Optional[dict]:
    """Picks an action; hand cards whose play would be rejected (locks, special play rules) are hidden and the choice redone."""
    import copy
    if game.pending_prompts or game.phase != "main" or game.active_player != pid:
        return _choose_ai_action_inner(game, pid)
    p = game.players[pid]
    original = list(p.hand)
    hidden = []
    marked = []
    try:
        for _ in range(12):
            a = _choose_ai_action_inner(game, pid)
            uid = (a or {}).get("hand_uid")
            is_ab = bool(a) and a.get("type") == "use_ability"
            if not a or (not uid and not is_ab) or (not is_ab and a.get("type") not in (
                    "play_trainer", "play_stadium", "attach_tool", "play_basic_bench", "evolve", "attach_energy")):
                return a
            try:
                g2 = copy.deepcopy(game)
                ok, _msg = g2.handle_action(pid, a)
            except Exception:
                ok = True
            if ok:
                return a
            if is_ab:
                sl = game._get_slot(pid, a.get("source", "active"))
                if sl is None:
                    return a
                marked.append((sl, sl.ability_used_turn))
                sl.ability_used_turn = game.turn_number
                tried = getattr(game, "_ai_ab_tried", None)
                if tried and tried.get("turn") == game.turn_number:
                    tried["n"][(sl.uid, int(a.get("ability_index", 0)))] = 99
                continue
            card = next((c for c in p.hand if c["uid"] == uid), None)
            if card is None:
                return a
            p.hand.remove(card)
            hidden.append(card)
        return {"type": "end_turn"}
    finally:
        if hidden:
            p.hand = original
        for sl, v in marked:
            sl.ability_used_turn = v


def _choose_ai_action_inner(game: TCGGame, pid: int = 1) -> Optional[dict]:
    if game.phase == "game_over":
        return None

    me = game.players[pid]
    opp = game.players[1 - pid]

    # 1. Resolve Pending Prompts first!
    if game.pending_prompts:
        prompt = game.pending_prompts[0]
        if prompt["pid"] != pid:
            return None
        ptype = prompt["type"]
        eff = prompt["effect"]

        if ptype == "choose_order":
            has_evo = any(CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") != "basic" for c in me.deck[:20])
            return {"type": "prompt_response", "choice": "first" if has_evo else "second"}

        if ptype == "choose_mulligan_draw":
            return {"type": "prompt_response", "count": min(prompt["max_cards"], max(0, len(me.deck) - 10))}

        if ptype == "choose_prizes":
            return {"type": "prompt_response", "auto": True}

        if ptype == "promote_active":
            best_target = prompt["targets"][0]["target"]
            best_val = -999
            for t in prompt["targets"]:
                idx = int(t["target"].split(":")[1])
                if not (0 <= idx < len(me.bench)):
                    continue
                sl = me.bench[idx]
                atk_idx = _best_playable_attack_index(game, pid, sl, opp.active)
                val = (250 if atk_idx is not None else 0) + sl.current_hp(game, pid) + len(sl.attached_energies) * 25
                if val > best_val:
                    best_val = val
                    best_target = t["target"]
            return {"type": "prompt_response", "target": best_target}

        if ptype == "choose_own_pokemon":
            targets = prompt["targets"]
            if eff == "switch_item":
                best_t = targets[0]["target"]
                best_v = -999
                for t in targets:
                    idx = int(t["target"].split(":")[1])
                    sl = me.bench[idx]
                    atk_idx = _best_playable_attack_index(game, pid, sl, opp.active)
                    v = (250 if atk_idx is not None else 0) + sl.current_hp(game, pid)
                    if v > best_v:
                        best_v = v
                        best_t = t["target"]
                return {"type": "prompt_response", "target": best_t}
            if eff == "attach_specific_card":
                # Prefer Active if needs energy, else strongest bench
                return {"type": "prompt_response", "target": targets[0]["target"]}
            if eff == "rare_candy_pick_basic":
                return {"type": "prompt_response", "target": targets[0]["target"]}
            targets_sorted = sorted(targets, key=lambda x: x["damage"], reverse=True)
            return {"type": "prompt_response", "target": targets_sorted[0]["target"]}

        if ptype == "choose_option":
            opts = prompt.get("options") or []
            if prompt.get("ai_value") is not None:
                return {"type": "prompt_response", "value": prompt["ai_value"]}
            return {"type": "prompt_response", "value": opts[0]["value"] if opts else None}

        if ptype == "choose_hand_stage2":
            return {"type": "prompt_response", "uid": prompt["options"][0]["uid"]}

        if ptype in ("choose_opp_bench", "choose_opp_any"):
            targets = sorted(prompt["targets"], key=lambda t: (t["max_hp"] - t["damage"]))
            return {"type": "prompt_response", "target": targets[0]["target"]}

        if ptype == "discard_hand_cards":
            req = prompt["count"]
            opts = list(prompt["options"])
            def expend_score(opt):
                cd = CARDS[opt["card_id"]]
                if cd["category"] == "energy" and cd.get("subtype") == "basic":
                    return 1
                if cd["category"] == "pokemon" and cd.get("stage") == "basic" and len(me.bench) >= 4:
                    return 2
                if cd["category"] == "trainer" and cd.get("subtype") == "stadium":
                    return 3
                return 6
            opts.sort(key=expend_score)
            return {"type": "prompt_response", "uids": [o["uid"] for o in opts[:req]]}

        if ptype == "choose_discard_card":
            opts = prompt["options"]
            pkm_opts = [o for o in opts if CARDS[o["card_id"]]["category"] == "pokemon"]
            chosen = pkm_opts[0] if pkm_opts else opts[0]
            return {"type": "prompt_response", "card_id": chosen["card_id"]}

        if ptype == "choose_card":
            opts = prompt["options"]
            board_en = {s.card_def["en_name"] for s in ([me.active] if me.active else []) + me.bench}
            best_cid = opts[0]["card_id"]
            best_sc = -1
            for o in opts:
                cd = CARDS[o["card_id"]]
                sc = 20
                if cd["category"] == "pokemon":
                    if cd.get("evolves_from") in board_en:
                        sc = 150 + (40 if cd.get("is_ex") else 0)
                    elif cd.get("stage") == "stage2" and any(h for h in me.hand if CARDS[h["card_id"]]["en_name"] == "Rare Candy"):
                        sc = 140
                    elif cd.get("stage") == "basic" and len(me.bench) < 4:
                        sc = 95 + (25 if cd.get("is_ex") else 0)
                elif cd["category"] == "trainer":
                    if cd["en_name"] in ("Rare Candy", "Lillie's Determination", "Crispin", "Boss's Orders", "Buddy-Buddy Poffin"):
                        sc = 130
                    else:
                        sc = 75
                elif cd["category"] == "energy":
                    has_e = any(CARDS[h["card_id"]]["category"] == "energy" for h in me.hand)
                    sc = 120 if not has_e else 45
                if sc > best_sc:
                    best_sc = sc
                    best_cid = o["card_id"]
            return {"type": "prompt_response", "card_id": best_cid}

    # 2. Setup Phase
    if game.phase == "setup":
        if me.setup_ready:
            return None
        basics = [
            c for c in me.hand
            if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"
        ]
        if me.active is None and basics:
            # Prefer high-HP non-Fezandipiti / non-Ursaluna basic for opening Active!
            def open_active_score(c):
                cd = CARDS[c["card_id"]]
                if cd["en_name"] == "Bloodmoon Ursaluna ex":
                    return -50
                if cd["en_name"] == "Fezandipiti ex":
                    return 10
                return cd.get("hp", 60) + (40 if cd.get("is_ex") else 0)
            basics.sort(key=open_active_score, reverse=True)
            return {"type": "setup_active", "hand_uid": basics[0]["uid"]}
        if len(me.bench) < 4 and basics:
            # Keep Bloodmoon Ursaluna ex in hand for late game unless nothing else
            non_ursa = [b for b in basics if CARDS[b["card_id"]]["en_name"] != "Bloodmoon Ursaluna ex"]
            if non_ursa:
                return {"type": "setup_bench", "hand_uid": non_ursa[0]["uid"]}
        if me.active is not None:
            return {"type": "setup_ready"}
        return None

    # 3. Main Phase
    if game.phase != "main" or game.active_player != pid:
        return None

    all_own = ([("active", me.active)] if me.active else []) + [(f"bench:{i}", b) for i, b in enumerate(me.bench)]

    # Step A: Play Stadium if beneficial & not already same name
    if not game.stadium_played:
        for h in me.hand:
            cd = CARDS[h["card_id"]]
            if cd["category"] == "trainer" and cd.get("subtype") == "stadium":
                if game.active_stadium_en_name() != cd["en_name"]:
                    return {"type": "play_stadium", "hand_uid": h["uid"]}

    # Step B: Evolve eligible Pokémon (natural Stage 1 / Stage 2 first, then Rare Candy!)
    if game.turn_number > 2:
        for h in me.hand:
            cd = CARDS[h["card_id"]]
            if cd["category"] == "pokemon" and cd.get("stage") in ("stage1", "stage2"):
                for tkey, sl in all_own:
                    if sl.card_def["en_name"] == cd.get("evolves_from") and sl.entered_turn < game.turn_number:
                        return {"type": "evolve", "hand_uid": h["uid"], "target": tkey}

        candy = next((h for h in me.hand if CARDS[h["card_id"]]["en_name"] == "Rare Candy"), None)
        if candy:
            stage2s = [h for h in me.hand if CARDS[h["card_id"]]["category"] == "pokemon" and CARDS[h["card_id"]].get("stage") == "stage2"]
            for _, sl in all_own:
                if sl.card_def.get("stage") == "basic" and sl.entered_turn < game.turn_number:
                    if any(can_rare_candy_evolve(sl.card_def["en_name"], CARDS[s2["card_id"]]) for s2 in stage2s):
                        return {"type": "play_trainer", "hand_uid": candy["uid"]}

    # Step C: Play Bench-filling Items (Precious Trolley, Buddy-Buddy Poffin) & Basics to Bench
    max_b = game.max_bench_size(pid)
    if len(me.bench) < max_b - 1:
        for h in me.hand:
            en = CARDS[h["card_id"]]["en_name"]
            if en in ("Precious Trolley", "Buddy-Buddy Poffin") and len(me.deck) > 2:
                return {"type": "play_trainer", "hand_uid": h["uid"]}

    if len(me.bench) < min(max_b, 6):
        for h in me.hand:
            cd = CARDS[h["card_id"]]
            if cd["category"] == "pokemon" and cd.get("stage") == "basic":
                if cd["en_name"] == "Bloodmoon Ursaluna ex" and opp.prizes_taken < 3 and len(me.bench) >= 2:
                    continue
                return {"type": "play_basic_bench", "hand_uid": h["uid"]}

    # Step D: Use Abilities (Recon Directive, Teal Dance, Flip the Script, Fan Call, Trade, Cursed Blast!)
    for tkey, sl in all_own:
        abilities = sl.card_def.get("abilities") or []
        for ab_idx, ab in enumerate(abilities):
            if sl.ability_used_turn == game.turn_number:
                continue
            ab_en = ab.get("en_name", "")
            if ab_en == "Fan Call" and game.turn_number <= 2 and len(me.deck) > 3:
                return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}
            if ab_en == "Recon Directive" and len(me.deck) >= 2:
                return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}
            if ab_en == "Teal Dance" and any(h["card_id"] == "energy-grass" for h in me.hand):
                return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}
            if ab_en == "Flip the Script" and game.ko_suffered_on_turn.get(pid) == game.turn_number - 1 and game.fezandipiti_used_turn != game.turn_number:
                return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}
            if ab_en == "Trade" and len(me.hand) >= 2 and len(me.deck) >= 3:
                return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}
            if ab_en == "Cursed Blast" and game.remaining_prizes_count(1 - pid) >= 2 and len(me.bench) >= 1 and opp.active:
                if opp.active.current_hp(game, 1 - pid) <= 130 or opp.active.card_def.get("is_ex"):
                    return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}

    # Step D-2: Generic use of dedicated ability handlers (engine/ability_ext.py)
    try:
        from engine.ability_ext import ACTIVE as _AB_ACTIVE
    except ImportError:
        _AB_ACTIVE = {}
    risky = {"Overvolt Discharge", "Teleporter", "Run Away Draw", "Flustered Leap", "Distorted Future", "Alluring Light",
             "Alluring Wings", "Torrential Heart", "Grand Wing", "Look for Prey"}
    tried = getattr(game, "_ai_ab_tried", None)
    if tried is None or tried.get("turn") != game.turn_number:
        tried = game._ai_ab_tried = {"turn": game.turn_number, "n": {}}
    for tkey, sl in all_own:
        for ab_idx, ab in enumerate(sl.card_def.get("abilities") or []):
            ab_en = ab.get("en_name", "")
            if ab_en not in _AB_ACTIVE or ab_en in risky:
                continue
            many = "as often as you like" in (ab.get("en_text") or "").lower()
            if sl.ability_used_turn == game.turn_number and not many:
                continue
            key = (sl.uid, ab_idx)
            if tried["n"].get(key, 0) >= (4 if many else 1):
                continue
            if ab_en == "Torrential Heart" and sl.current_hp(game, pid) <= 60:
                continue
            tried["n"][key] = tried["n"].get(key, 0) + 1
            return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}
    # Distorted Future / Grand Wing: only when the opponent holds a big hand
    for tkey, sl in all_own:
        for ab_idx, ab in enumerate(sl.card_def.get("abilities") or []):
            if ab.get("en_name") in ("Distorted Future", "Grand Wing") and len(opp.hand) >= 6 and sl.ability_used_turn != game.turn_number:
                key = (sl.uid, ab_idx)
                if tried["n"].get(key):
                    continue
                tried["n"][key] = 1
                return {"type": "use_ability", "source": tkey, "ability_index": ab_idx}

    # Step E: Attach Pokémon Tools intelligently
    for h in me.hand:
        cd = CARDS[h["card_id"]]
        if cd["category"] == "trainer" and cd.get("subtype") == "tool":
            if cd["en_name"] == "Sparkling Crystal":
                tera_sl = next((tk for tk, s in all_own if s.card_def.get("is_tera") and s.attached_tool is None), None)
                if tera_sl:
                    return {"type": "attach_tool", "hand_uid": h["uid"], "target": tera_sl}
            else:
                free_sl = next((tk for tk, s in all_own if s.attached_tool is None), None)
                if free_sl:
                    return {"type": "attach_tool", "hand_uid": h["uid"], "target": free_sl}

    # Step F: Play Search / Acceleration Items
    for h in me.hand:
        cd = CARDS[h["card_id"]]
        if cd["category"] != "trainer" or cd.get("subtype") != "item":
            continue
        en = cd["en_name"]
        if en in ("Tera Orb", "Fighting Gong", "Bug Catching Set") and len(me.deck) > 2:
            return {"type": "play_trainer", "hand_uid": h["uid"]}
        if en == "Ultra Ball" and len(me.hand) >= 4 and len(me.deck) > 2:
            return {"type": "play_trainer", "hand_uid": h["uid"]}
        if en == "Night Stretcher" and any(
            CARDS[d["card_id"]]["category"] == "pokemon"
            or (CARDS[d["card_id"]]["category"] == "energy" and CARDS[d["card_id"]].get("subtype") == "basic")
            for d in me.discard
        ):
            return {"type": "play_trainer", "hand_uid": h["uid"]}
        if en == "Energy Retrieval" and sum(1 for d in me.discard if CARDS[d["card_id"]]["category"] == "energy" and CARDS[d["card_id"]].get("subtype") == "basic") >= 2:
            return {"type": "play_trainer", "hand_uid": h["uid"]}
        if en == "Glass Trumpet":
            has_tera = any(s.card_def.get("is_tera") for _, s in all_own)
            has_col_b = any(b.card_def.get("type") == "Colorless" for b in me.bench)
            has_be = any(CARDS[d["card_id"]]["category"] == "energy" and CARDS[d["card_id"]].get("subtype") == "basic" for d in me.discard)
            if has_tera and has_col_b and has_be:
                return {"type": "play_trainer", "hand_uid": h["uid"]}
        if en == "N's PP Up":
            if any(b.card_def.get("owner") == "N" for b in me.bench) and any(CARDS[d["card_id"]]["category"] == "energy" and CARDS[d["card_id"]].get("subtype") == "basic" for d in me.discard):
                return {"type": "play_trainer", "hand_uid": h["uid"]}
        if en == "Unfair Stamp" and game.ko_suffered_on_turn.get(pid) == game.turn_number - 1:
            return {"type": "play_trainer", "hand_uid": h["uid"]}

    # Step G: Play Supporter (1 per turn)
    if not game.supporter_played:
        for h in me.hand:
            cd = CARDS[h["card_id"]]
            if cd["category"] != "trainer" or cd.get("subtype") != "supporter":
                continue
            if game.turn_number == 1 and not can_play_supporter_first_turn(cd):
                continue
            en = cd["en_name"]
            if en == "Briar" and game.remaining_prizes_count(1 - pid) == 2 and me.active and me.active.card_def.get("is_tera"):
                return {"type": "play_trainer", "hand_uid": h["uid"]}
            if en == "Crispin" and any(CARDS[d["card_id"]]["category"] == "energy" and CARDS[d["card_id"]].get("subtype") == "basic" for d in me.deck):
                return {"type": "play_trainer", "hand_uid": h["uid"]}
            if en == "Firebreather" and any(d["card_id"] == "energy-fire" for d in me.deck):
                return {"type": "play_trainer", "hand_uid": h["uid"]}
            if en == "Carmine" and len(me.hand) <= 4 and len(me.deck) >= 7:
                return {"type": "play_trainer", "hand_uid": h["uid"]}
            if en == "Lillie's Determination" and len(me.hand) <= 5 and len(me.deck) >= 8:
                return {"type": "play_trainer", "hand_uid": h["uid"]}
            if en == "Judge" and (len(me.hand) <= 3 or len(opp.hand) >= 8) and len(me.deck) >= 6:
                return {"type": "play_trainer", "hand_uid": h["uid"]}
            if en == "Boss's Orders" and opp.bench and me.active and game.ai_difficulty != "easy":
                if any(b.current_hp(game, 1 - pid) <= 120 for b in opp.bench):
                    return {"type": "play_trainer", "hand_uid": h["uid"]}

    # Step H: Attach Energy (1 per turn)
    if not game.energy_attached:
        energies = [h for h in me.hand if CARDS[h["card_id"]]["category"] == "energy"]
        if energies:
            # Prefer Neo Upper Energy on Stage 2!
            neo = next((e for e in energies if CARDS[e["card_id"]]["en_name"] == "Neo Upper Energy"), None)
            s2_target = next((tk for tk, s in all_own if s.card_def.get("stage") == "stage2"), None)
            if neo and s2_target:
                return {"type": "attach_energy", "hand_uid": neo["uid"], "target": s2_target}

            # Filter out Team Rocket's Energy unless a Team Rocket's Pokémon is on board
            tr_target = next((tk for tk, s in all_own if s.card_def.get("owner") == "Team Rocket"), None)
            tr_energy = next((e for e in energies if CARDS[e["card_id"]]["en_name"] == "Team Rocket's Energy"), None)
            if tr_energy and tr_target:
                return {"type": "attach_energy", "hand_uid": tr_energy["uid"], "target": tr_target}

            usable_energies = [e for e in energies if CARDS[e["card_id"]]["en_name"] != "Team Rocket's Energy"]
            if usable_energies:
                non_jet = [e for e in usable_energies if CARDS[e["card_id"]]["en_name"] != "Jet Energy"]
                chosen_e = non_jet[0] if non_jet else usable_energies[0]
                target_key = "active"
                if me.active and _best_playable_attack_index(game, pid, me.active, opp.active) is not None and me.bench:
                    # Active can already attack -> power up strongest bench attacker!
                    best_b_idx = max(range(len(me.bench)), key=lambda idx: me.bench[idx].effective_max_hp(game, pid))
                    if CARDS[chosen_e["card_id"]]["en_name"] != "Jet Energy":
                        target_key = f"bench:{best_b_idx}"
                return {"type": "attach_energy", "hand_uid": chosen_e["uid"], "target": target_key}

    # Step I: Switch / Retreat if Active cannot attack and Bench has ready attacker!
    if me.active and me.bench:
        active_atk = _best_playable_attack_index(game, pid, me.active, opp.active)
        immob = ("asleep" in me.active.statuses or "paralyzed" in me.active.statuses)
        ready_b = next(
            (i for i, b in enumerate(me.bench) if _best_playable_attack_index(game, pid, b, opp.active) is not None and b.current_hp(game, pid) >= 70),
            None,
        )
        if (active_atk is None or immob) and ready_b is not None:
            sw = next((h for h in me.hand if CARDS[h["card_id"]]["en_name"] == "Switch"), None)
            if sw:
                return {"type": "play_trainer", "hand_uid": sw["uid"]}
            jet = next((h for h in me.hand if CARDS[h["card_id"]]["en_name"] == "Jet Energy"), None)
            if jet and not game.energy_attached:
                return {"type": "attach_energy", "hand_uid": jet["uid"], "target": f"bench:{ready_b}"}
            if not immob and not game.retreated and not me.active.is_fossil_body:
                rcost = me.active.effective_retreat_cost(game, pid)
                if game._select_retreat_energies(me.active, rcost) is not None:
                    return {"type": "retreat", "bench_index": ready_b}

    # Step J: Play Damage Boosters (Premium Power Pro) & Attack!
    if game.turn_number > 1 and me.active and opp.active:
        immob = ("asleep" in me.active.statuses or "paralyzed" in me.active.statuses)
        if not immob:
            atk_idx = _best_playable_attack_index(game, pid, me.active, opp.active)
            if atk_idx is not None:
                if me.active.card_def.get("type") == "Fighting":
                    ppp = next((h for h in me.hand if CARDS[h["card_id"]]["en_name"] == "Premium Power Pro"), None)
                    if ppp:
                        return {"type": "play_trainer", "hand_uid": ppp["uid"]}
                return {"type": "attack", "attack_index": atk_idx}

    return {"type": "end_turn"}
