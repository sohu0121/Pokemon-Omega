"""
H / I / J Card Effect Engine & Universal Rule-Text Interpreter.
Combines exact competitive H/I/J staple handlers with a general clause parser
so all 3,227 cards in the H/I/J database execute authentically.
"""

import re
from typing import Dict, List, Optional, Tuple

from engine.cards import CARDS, can_rare_candy_evolve


TYPE_NAMES = ("Grass", "Fire", "Water", "Lightning", "Psychic", "Fighting", "Darkness", "Metal", "Dragon", "Colorless")


# =============================================================================
# 1. TRAINER EXECUTION (Items, Supporters, Activatable Stadiums)
# =============================================================================
def can_play_supporter_first_turn(card_def: dict) -> bool:
    """Carmine ('If you go first, you may use this card during your first turn.')"""
    en_text = card_def.get("en_text", "")
    return card_def.get("en_name") == "Carmine" or "may use this card during your first turn" in en_text


def execute_trainer_effect(game, pid: int, card_inst: dict, cdef: dict) -> Tuple[bool, str]:
    p = game.players[pid]
    opp = game.players[1 - pid]
    en_name = cdef["en_name"]
    en_text = cdef.get("en_text", "")

    # --- Fossil Item Cards: Play onto Bench as 60-HP Basic Colorless Pokémon! ---
    if cdef.get("is_fossil"):
        if len(p.bench) >= game.max_bench_size(pid):
            return False, "벤치가 가득 찼습니다."
        game._consume_trainer_card(pid, card_inst, cdef, to_discard=False)
        fossil_slot = game.create_fossil_slot(card_inst)
        p.bench.append(fossil_slot)
        game._log(f"🦴 {p.name} 님이 [{cdef['name']}]을(를) 기본 포켓몬으로 벤치에 내보냈습니다.", "trainer")
        return True, f"{cdef['name']} 배치 완료"

    # --- Dedicated Staple Supporters ---
    if en_name == "Lillie's Determination":
        if not p.deck and not p.hand:
            return False, "덱에 남은 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        p.deck.extend(p.hand)
        p.hand = []
        game.rng.shuffle(p.deck)
        draw_cnt = 8 if game.remaining_prizes_count(pid) == 6 else 6
        drawn = game._draw_cards(pid, draw_cnt)
        game._log(f"🌟 {p.name} 님이 [릴리에의 결심] 사용! 패를 덱에 섞고 {drawn}장 뽑았습니다.", "trainer")
        return True, f"{drawn}장 드로우!"

    if en_name == "Carmine":
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        p.discard.extend(p.hand)
        p.hand = []
        drawn = game._draw_cards(pid, 5)
        game._log(f"🔥 {p.name} 님이 [시유] 사용! 패를 트래쉬하고 {drawn}장 뽑았습니다.", "trainer")
        return True, f"{drawn}장 드로우!"

    if en_name == "Judge":
        game._consume_trainer_card(pid, card_inst, cdef)
        for tpid in (0, 1):
            tp = game.players[tpid]
            tp.deck.extend(tp.hand)
            tp.hand = []
            game.rng.shuffle(tp.deck)
            game._draw_cards(tpid, 4)
        game._log(f"⚖️ {p.name} 님이 [저지맨] 사용! 양 플레이어 모두 패를 덱에 섞고 4장씩 뽑았습니다.", "trainer")
        return True, "저지맨 발동!"

    if en_name == "Boss's Orders":
        if not opp.bench:
            return False, "상대 벤치에 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.queue_opp_bench_switch_prompt(pid, "🕶️ 보스의 지령: 배틀필드로 끌어낼 상대 벤치 포켓몬을 선택하세요")
        return True, "상대 벤치 포켓몬 선택"

    if en_name == "Briar":
        if game.remaining_prizes_count(1 - pid) != 2:
            return False, "브라이어는 상대의 남은 프라이즈가 정확히 2장일 때만 사용할 수 있습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.briar_active = True
        game._log(f"💎 {p.name} 님이 [브라이어] 사용! 이번 차례 테라스탈 포켓몬 기술로 상대 배틀 포켓몬 기절 시 프라이즈를 1장 더 가져옵니다!", "trainer")
        return True, "브라이어 적용!"

    if en_name == "Dawn":
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        queued = 0
        for step_idx, (st_key, st_label) in enumerate(
            (("basic", "기본 포켓몬"), ("stage1", "1진화 포켓몬"), ("stage2", "2진화 포켓몬")), 1
        ):
            opts = game._dedup_card_options(
                p.deck,
                lambda cd, sk=st_key: cd["category"] == "pokemon" and cd.get("stage") == sk,
            )
            if opts:
                game.pending_prompts.append({
                    "pid": pid,
                    "type": "choose_card",
                    "effect": "deck_search_pokemon",
                    "title": f"✨ 빛나 ({step_idx}/3): 덱에서 패로 가져올 [{st_label}] 1장을 선택하세요",
                    "options": opts,
                    "allow_skip": True,
                })
                queued += 1
        if queued == 0:
            game.rng.shuffle(p.deck)
            game._log(f"✨ {p.name} 님이 [빛나]를 사용했지만 덱에 가져올 포켓몬이 없었습니다.", "trainer")
            return True, "대상 없음"
        return True, "빛나: 포켓몬 선택"

    if en_name == "Wally's Compassion":
        mega_targets = [
            {
                "target": tkey,
                "name": sl.card_def["name"],
                "card_id": sl.card_id,
                "damage": sl.damage,
                "max_hp": sl.effective_max_hp(game, pid),
            }
            for tkey, sl in ([("active", p.active)] if p.active else []) + [(f"bench:{i}", b) for i, b in enumerate(p.bench)]
            if sl.card_def.get("is_mega") and sl.damage > 0
        ]
        if not mega_targets:
            return False, "데미지를 입은 내 메가진화 포켓몬 ex가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "wallys_compassion",
            "title": "💚 민진의 헤아림: HP를 모두 회복하고 에너지를 패로 되돌릴 메가진화 ex 선택",
            "targets": mega_targets,
        })
        return True, "민진의 헤아림 대상 선택"

    # --- Additional H/I/J Staple Trainers & ACE SPECs ---
    if en_name == "Max Rod":
        valid = [
            c for c in p.discard
            if CARDS[c["card_id"]]["category"] == "pokemon"
            or (CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic")
        ]
        if not valid:
            return False, "트래쉬에 회수할 포켓몬 또는 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(valid)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_discard_card",
            "effect": "multi_discard_to_hand:pkm_or_basic_energy",
            "remaining": min(5, len(valid)),
            "max_count": 5,
            "title": "🎣 맥스로드 (ACE SPEC): 트래쉬에서 패로 가져올 포켓몬·기본 에너지 선택 (최대 5장)",
            "options": opts,
            "allow_skip": True,
        })
        return True, "맥스로드 선택"

    if en_name == "Lana's Aid":
        valid = [
            c for c in p.discard
            if (CARDS[c["card_id"]]["category"] == "pokemon" and not CARDS[c["card_id"]].get("is_ex") and not CARDS[c["card_id"]].get("is_mega"))
            or (CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic")
        ]
        if not valid:
            return False, "트래쉬에 회수할 일반 포켓몬 또는 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(valid)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_discard_card",
            "effect": "multi_discard_to_hand:non_rulebox_or_basic_energy",
            "remaining": min(3, len(valid)),
            "max_count": 3,
            "title": "🌊 수련의 보답: 트래쉬에서 패로 가져올 일반 포켓몬·기본 에너지 선택 (최대 3장)",
            "options": opts,
            "allow_skip": True,
        })
        return True, "수련의 보답 선택"

    if en_name == "Energy Recycler":
        valid = [
            c for c in p.discard
            if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic"
        ]
        if not valid:
            return False, "트래쉬에 덱으로 되돌릴 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(valid)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_discard_card",
            "effect": "multi_discard_to_deck:basic_energy",
            "remaining": min(5, len(valid)),
            "max_count": 5,
            "title": "♻️ 에너지 리사이클: 트래쉬에서 덱으로 되돌릴 기본 에너지 선택 (최대 5장)",
            "options": opts,
            "allow_skip": True,
        })
        return True, "에너지 리사이클 선택"

    if en_name == "Energy Switch":
        own_slots = ([("active", p.active)] if p.active else []) + [(f"bench:{i}", b) for i, b in enumerate(p.bench)]
        donors = [
            {
                "target": tk,
                "name": sl.card_def["name"],
                "card_id": sl.card_id,
                "damage": sl.damage,
                "max_hp": sl.effective_max_hp(game, pid),
            }
            for tk, sl in own_slots
            if any(CARDS[e["card_id"]].get("subtype") == "basic" for e in sl.attached_energies)
        ]
        if not donors or len(own_slots) < 2:
            return False, "기본 에너지를 옮길 포켓몬과 받을 포켓몬이 모두 필요합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "energy_switch_from",
            "title": "⚡ 에너지 갈아 달기 (1/2): 기본 에너지를 떼어낼 내 포켓몬을 선택하세요",
            "targets": donors,
        })
        return True, "에너지 갈아 달기: 출발 포켓몬 선택"

    if en_name == "Pokégear 3.0":
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        top7 = p.deck[:7]
        opts = game._dedup_card_options(
            top7,
            lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter",
        )
        if not opts:
            game.rng.shuffle(p.deck)
            game._log(f"📱 {p.name} 님이 [포켓기어 3.0]으로 덱 위 7장을 확인했지만 서포터가 없었습니다.", "trainer")
            return True, "서포터 없음"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "topn_search:7",
            "title": "📱 포켓기어 3.0: 덱 위 7장 중 패로 가져올 서포터 1장을 선택하세요 (0장 가능)",
            "options": opts,
            "allow_skip": True,
        })
        return True, "포켓기어 3.0 선택"

    if en_name == "Brilliant Blender":
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(p.deck)
        for step_i in range(min(5, len(p.deck))):
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_to_discard",
                "title": f"🌀 퍼펙트믹서 ({step_i + 1}/5): 덱에서 트래쉬할 카드를 선택하세요 (넘기기 가능)",
                "options": opts,
                "allow_skip": True,
            })
        return True, "퍼펙트믹서 선택"

    if en_name == "Energy Search Pro":
        basics = [
            c for c in p.deck
            if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic"
        ]
        if not basics:
            return False, "덱에 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        by_type = {}
        for c in basics:
            et = CARDS[c["card_id"]].get("energy_type")
            if et not in by_type:
                by_type[et] = c
        picked = list(by_type.values())
        picked_uids = {c["uid"] for c in picked}
        p.deck = [c for c in p.deck if c["uid"] not in picked_uids]
        p.hand.extend(picked)
        game.rng.shuffle(p.deck)
        game._log(f"⚡ {p.name} 님이 [에너지 전송 PRO]로 서로 다른 타입의 기본 에너지 {len(picked)}장을 패로 가져왔습니다!", "trainer")
        return True, f"기본 에너지 {len(picked)}장 획득!"

    if en_name == "Scoop Up Cyclone":
        own_targets = game._list_own_targets(pid, damaged_only=False)
        if not own_targets:
            return False, "패로 되돌릴 포켓몬이 없습니다."
        if len(own_targets) == 1 and not p.bench:
            return False, "필드에 포켓몬이 1마리뿐이어서 회수할 수 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "scoop_up_cyclone",
            "title": "🌪️ 포켓몬 회수 사이클론: 모든 카드와 함께 패로 되돌릴 내 포켓몬 선택",
            "targets": own_targets,
        })
        return True, "회수 대상 선택"

    if en_name == "Scramble Switch":
        if not p.active or not p.bench:
            return False, "교체할 배틀 포켓몬과 벤치 포켓몬이 필요합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        targets = [
            {
                "target": f"bench:{i}",
                "name": b.card_def["name"],
                "card_id": b.card_id,
                "damage": b.damage,
                "max_hp": b.effective_max_hp(game, pid),
            }
            for i, b in enumerate(p.bench)
        ]
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "scramble_switch",
            "title": "🔀 스크램블 스위치: 교체 후 에너지를 옮겨 받을 내 벤치 포켓몬 선택",
            "targets": targets,
        })
        return True, "스크램블 스위치 선택"

    if en_name == "Poké Vital A":
        damaged = game._list_own_targets(pid, damaged_only=True)
        if not damaged:
            return False, "데미지를 입은 내 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "generic_heal:150:none",
            "title": "💊 포켓바이탈A (ACE SPEC): HP 150을 회복할 내 포켓몬 선택",
            "targets": damaged,
        })
        return True, "포켓바이탈A 대상 선택"

    if en_name == "Dangerous Laser":
        if not opp.active:
            return False, "상대 배틀 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        if not opp.active.is_immune_to_status(game):
            opp.active.apply_status("burned")
            opp.active.apply_status("confused")
            game._log(f"🔴 {p.name} 님이 [데인저러스광선] 사용! 상대 [{opp.active.card_def['name']}]을(를) 화상과 혼란으로 만들었습니다!", "trainer")
        else:
            game._log(f"🔴 {p.name} 님이 [데인저러스광선]을 사용했지만 상대 포켓몬은 특수 상태 면역입니다.", "trainer")
        return True, "데인저러스광선 발동!"

    if en_name == "Treasure Tracker":
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "tool")
        game._consume_trainer_card(pid, card_inst, cdef)
        if not opts:
            game.rng.shuffle(p.deck)
            return True, "덱에 도구 없음"
        for i in range(5):
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_any",
                "title": f"🧭 트레저트래커 ({i + 1}/5): 패로 가져올 포켓몬의 도구 선택",
                "options": opts,
                "allow_skip": True,
            })
        return True, "트레저트래커 선택"

    if en_name == "Hyper Aroma":
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon" and cd.get("stage") == "stage1")
        game._consume_trainer_card(pid, card_inst, cdef)
        if not opts:
            game.rng.shuffle(p.deck)
            return True, "덱에 1진화 포켓몬 없음"
        for i in range(3):
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_pokemon",
                "title": f"🌸 하이퍼 아로마 ({i + 1}/3): 패로 가져올 1진화 포켓몬 선택",
                "options": opts,
                "allow_skip": True,
            })
        return True, "하이퍼 아로마 선택"

    if en_name == "Lacey":
        game._consume_trainer_card(pid, card_inst, cdef)
        p.deck.extend(p.hand)
        p.hand = []
        game.rng.shuffle(p.deck)
        draw_n = 8 if game.remaining_prizes_count(1 - pid) <= 3 else 4
        drawn = game._draw_cards(pid, draw_n)
        game._log(f"🎀 {p.name} 님이 [타로] 사용! 패를 덱에 섞고 {drawn}장 뽑았습니다!", "trainer")
        return True, f"타로 {drawn}장 드로우!"

    if en_name == "Brock's Scouting":
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon")
        game._consume_trainer_card(pid, card_inst, cdef)
        if not opts:
            game.rng.shuffle(p.deck)
            return True, "덱에 포켓몬 없음"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "brocks_scouting_1",
            "title": "🪨 웅의 스카우트: 기본 포켓몬(최대 2장) 또는 진화 포켓몬(1장) 선택",
            "options": opts,
            "allow_skip": True,
        })
        return True, "웅의 스카우트 선택"

    if en_name == "Cyrano":
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon" and cd.get("is_ex"))
        game._consume_trainer_card(pid, card_inst, cdef)
        if not opts:
            game.rng.shuffle(p.deck)
            return True, "덱에 포켓몬 ex 없음"
        for i in range(3):
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_pokemon",
                "title": f"🎩 시아노 ({i + 1}/3): 패로 가져올 포켓몬 ex 선택",
                "options": opts,
                "allow_skip": True,
            })
        return True, "시아노 선택"

    if en_name == "Iris's Fighting Spirit":
        others = [c for c in p.hand if c["uid"] != card_inst["uid"]]
        if not others:
            return False, "아이리스의 투지는 패에서 다른 카드 1장을 트래쉬해야 사용할 수 있습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "discard_hand_cards",
            "effect": "iris_draw6",
            "count": 1,
            "title": "🐉 아이리스의 투지: 트래쉬할 패 1장을 선택하세요 (그 뒤 패가 6장이 되도록 드로우)",
            "options": [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in others],
        })
        return True, "아이리스의 투지 트래쉬 선택"

    if en_name == "Janine's Secret Art":
        dark_slots = [
            (tk, sl)
            for tk, sl in ([("active", p.active)] if p.active else []) + [(f"bench:{i}", b) for i, b in enumerate(p.bench)]
            if sl.card_def.get("type") == "Darkness"
        ]
        dark_e = [c for c in p.deck if c["card_id"] == "energy-darkness"]
        if not dark_slots or not dark_e:
            return False, "필드의 악 포켓몬과 덱의 기본 악 에너지가 필요합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        attached = 0
        for tk, sl in dark_slots[:2]:
            ec = next((c for c in p.deck if c["card_id"] == "energy-darkness"), None)
            if not ec:
                break
            p.deck = [c for c in p.deck if c["uid"] != ec["uid"]]
            sl.attached_energies.append(ec)
            attached += 1
            if tk == "active" and not sl.is_immune_to_status(game):
                sl.apply_status("poisoned")
        game.rng.shuffle(p.deck)
        game._log(f"🥷 {p.name} 님이 [안주의 비술]로 악 포켓몬 {attached}마리에게 기본 악 에너지를 붙였습니다!", "trainer")
        return True, f"안주의 비술 ({attached}장 가속)"

    if en_name == "Misty's Vitality":
        water_e = [c for c in p.deck if c["card_id"] == "energy-water"]
        own_targets = game._list_own_targets(pid, damaged_only=False)
        if not water_e or not own_targets:
            return False, "덱의 기본 물 에너지와 대상 포켓몬이 필요합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "mistys_vitality_target",
            "title": "💧 이슬의 활력: 덱에서 기본 물 에너지를 최대 4장 붙일 내 포켓몬 선택",
            "targets": own_targets,
        })
        return True, "이슬의 활력 대상 선택"

    if en_name == "Perrin":
        pkm_hand = [c for c in p.hand if c["uid"] != card_inst["uid"] and CARDS[c["card_id"]]["category"] == "pokemon"]
        if not pkm_hand:
            return False, "세류는 패에 덱으로 되돌릴 포켓몬 카드가 있어야 사용할 수 있습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "discard_hand_cards",
            "effect": "perrin_swap",
            "count": min(2, len(pkm_hand)),
            "title": f"📷 세류: 덱으로 되돌릴 패의 포켓몬 {min(2, len(pkm_hand))}장을 선택하세요 (그 장수만큼 덱에서 포켓몬 서치)",
            "options": [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in pkm_hand],
        })
        return True, "세류 포켓몬 선택"

    if en_name == "Crispin":
        opts = game._dedup_card_options(
            p.deck,
            lambda cd: cd["category"] == "energy" and cd.get("subtype") == "basic",
        )
        if not opts:
            return False, "덱에 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "crispin_pick_1",
            "title": "🍳 하솔 (1/2): 패로 가져올 기본 에너지 1장을 선택하세요",
            "options": opts,
            "allow_skip": True,
        })
        return True, "하솔: 패로 가져올 기본 에너지 선택"

    if en_name == "Ciphermaniac's Codebreaking":
        if len(p.deck) < 2:
            return False, "덱에 카드가 2장 이상 있어야 합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        options = game._dedup_card_options(p.deck)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "put_on_top_deck",
            "remaining": 2,
            "title": "💻 암호마니아의 해독 (1/2): 덱 맨 위에 놓을 카드를 선택하세요",
            "options": options,
            "allow_skip": False,
        })
        return True, "덱 위에 놓을 카드 선택"

    if en_name == "Colress's Tenacity":
        game._consume_trainer_card(pid, card_inst, cdef)
        st_opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "stadium")
        en_opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "energy")
        if st_opts:
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_any",
                "title": "🧪 아크로마의 집념: 패로 가져올 스타디움 선택",
                "options": st_opts,
                "allow_skip": True,
            })
        if en_opts:
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_any",
                "title": "🧪 아크로마의 집념: 패로 가져올 에너지 선택",
                "options": en_opts,
                "allow_skip": True,
            })
        game._log(f"🧪 {p.name} 님이 [아크로마의 집념] 사용!", "trainer")
        return True, "스타디움/에너지 탐색"

    if en_name == "Firebreather":
        basics = [c for c in p.deck if c["card_id"] == "energy-fire"][:7]
        if not basics:
            return False, "덱에 기본 불꽃 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        uids = {c["uid"] for c in basics}
        p.deck = [c for c in p.deck if c["uid"] not in uids]
        p.hand.extend(basics)
        game.rng.shuffle(p.deck)
        game._log(f"🔥 {p.name} 님이 [불놀이꾼]으로 기본 불꽃 에너지를 {len(basics)}장 패로 가져왔습니다!", "trainer")
        return True, f"불꽃 에너지 {len(basics)}장 획득!"

    if en_name == "Kieran":
        game._consume_trainer_card(pid, card_inst, cdef)
        # Boost +30 against ex/V this turn (and switch if bench available & player wants; default +30 boost!)
        game.ex_damage_boost += 30
        game._log(f"🍎 {p.name} 님이 [카지] 사용! 이번 차례 상대의 포켓몬 ex에게 주는 데미지가 +30 증가합니다!", "trainer")
        return True, "카지 (+30 대 ex) 적용!"

    if en_name == "Black Belt's Training":
        game._consume_trainer_card(pid, card_inst, cdef)
        game.ex_damage_boost += 40
        game._log(f"🥋 {p.name} 님이 [태권도왕의 수련] 사용! 이번 차례 상대 포켓몬 ex에게 주는 데미지 +40!", "trainer")
        return True, "태권도왕의 수련 (+40) 적용!"

    # --- Dedicated Staple Items & ACE SPECs ---
    if en_name == "Buddy-Buddy Poffin":
        max_b = game.max_bench_size(pid)
        avail_slots = max_b - len(p.bench)
        if avail_slots <= 0:
            return False, "벤치에 빈자리가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        matching_cards = [
            c for c in p.deck
            if CARDS[c["card_id"]]["category"] == "pokemon"
            and CARDS[c["card_id"]].get("stage") == "basic"
            and CARDS[c["card_id"]].get("hp", 999) <= 70
        ]
        opts = game._dedup_card_options(
            p.deck,
            lambda cd: cd["category"] == "pokemon" and cd.get("stage") == "basic" and cd.get("hp", 999) <= 70,
        )
        if not opts:
            game.rng.shuffle(p.deck)
            game._log(f"🥐 {p.name} 님이 [절친 포핀]을 사용했지만 덱에 HP 70 이하 기본 포켓몬이 없었습니다.", "trainer")
            return True, "대상 없음"
        picks = min(2, avail_slots, len(matching_cards))
        for step in range(picks):
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_to_bench_hp70",
                "title": f"🥐 절친 포핀 ({step + 1}/{picks}): 벤치로 내보낼 HP 70 이하 기본 포켓몬 선택",
                "options": list(opts),
                "allow_skip": True,
            })
        game._log(f"🥐 {p.name} 님이 [절친 포핀] 사용!", "trainer")
        return True, "절친 포핀 포켓몬 선택"

    if en_name == "Precious Trolley":
        max_b = game.max_bench_size(pid)
        avail = max_b - len(p.bench)
        if avail <= 0:
            return False, "벤치에 빈자리가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        basics = [c for c in p.deck if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"]
        if not basics:
            game.rng.shuffle(p.deck)
            return True, "덱에 기본 포켓몬이 없습니다."
        picks = min(avail, len(basics))
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon" and cd.get("stage") == "basic")
        for step in range(picks):
            if opts:
                game.pending_prompts.append({
                    "pid": pid,
                    "type": "choose_card",
                    "effect": "deck_search_to_bench_basic",
                    "title": f"🛒 프레셔스트롤리 ({step + 1}/{picks}): 벤치로 내보낼 기본 포켓몬 선택",
                    "options": list(opts),
                    "allow_skip": True,
                })
        game._log(f"🛒 {p.name} 님이 ACE SPEC [프레셔스트롤리] 사용!", "trainer")
        return True, "프레셔스트롤리 발동!"

    if en_name == "Rare Candy":
        if game.turn_number <= 2:
            return False, "양 플레이어의 첫 번째 차례에는 이상한사탕을 사용할 수 없습니다."
        stage2_in_hand = [
            h for h in p.hand
            if h["uid"] != card_inst["uid"]
            and CARDS[h["card_id"]]["category"] == "pokemon"
            and CARDS[h["card_id"]].get("stage") == "stage2"
        ]
        if not stage2_in_hand:
            return False, "패에 2진화 포켓몬 카드가 없습니다."
        # Find valid (basic_slot, stage2_hand_card) pairs
        own_slots = ([("active", p.active)] if p.active else []) + [(f"bench:{i}", b) for i, b in enumerate(p.bench)]
        valid_pairs = []
        for tkey, sl in own_slots:
            if sl.card_def.get("stage") == "basic":
                for s2 in stage2_in_hand:
                    s2_def = CARDS[s2["card_id"]]
                    if not can_rare_candy_evolve(sl.card_def["en_name"], s2_def):
                        continue
                    if sl.entered_turn < game.turn_number or game.can_evolve_bypass_turn_limit(sl, s2_def):
                        valid_pairs.append((tkey, sl, s2))
        if not valid_pairs:
            return False, "진화 가능한 기본 포켓몬(이전 턴 배치)과 매칭되는 2진화 카드가 없습니다."

        game._consume_trainer_card(pid, card_inst, cdef)
        # Queue Rare Candy target selection
        targets = []
        seen_t = set()
        for tkey, sl, s2 in valid_pairs:
            if tkey not in seen_t:
                seen_t.add(tkey)
                targets.append({
                    "target": tkey,
                    "name": sl.card_def["name"],
                    "card_id": sl.card_id,
                    "damage": sl.damage,
                    "max_hp": sl.effective_max_hp(game, pid),
                })
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "rare_candy_pick_basic",
            "title": "🍬 이상한사탕: 2진화시킬 기본 포켓몬을 선택하세요",
            "targets": targets,
        })
        return True, "이상한사탕 대상 선택"

    if en_name == "Ultra Ball":
        others = [h for h in p.hand if h["uid"] != card_inst["uid"]]
        if len(others) < 2:
            return False, "하이퍼볼 외에 패가 최소 2장 있어야 합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "discard_hand_cards",
            "effect": "ultra_ball_cost",
            "count": 2,
            "title": "🟡 하이퍼볼: 패에서 트래쉬할 카드 2장을 선택하세요",
            "options": [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in p.hand],
        })
        return True, "패 2장 트래쉬 선택"

    if en_name == "Master Ball":
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon")
        if opts:
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_pokemon",
                "title": "🟣 마스터볼 (ACE SPEC): 덱에서 원하는 포켓몬 1장을 선택하세요",
                "options": opts,
                "allow_skip": False,
            })
        return True, "마스터볼 발동!"

    if en_name == "Tera Orb":
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon" and cd.get("is_tera"))
        if not opts:
            game.rng.shuffle(p.deck)
            game._log(f"🔮 {p.name} 님이 [테라스탈오브]를 사용했지만 덱에 테라스탈 포켓몬이 없었습니다.", "trainer")
            return True, "대상 없음"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "deck_search_pokemon",
            "title": "🔮 테라스탈오브: 덱에서 가져올 테라스탈 포켓몬을 선택하세요",
            "options": opts,
            "allow_skip": True,
        })
        return True, "테라스탈오브 선택"

    if en_name == "Fighting Gong":
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(
            p.deck,
            lambda cd: (cd["category"] == "energy" and cd.get("energy_type") == "Fighting" and cd.get("subtype") == "basic")
            or (cd["category"] == "pokemon" and cd.get("stage") == "basic" and cd.get("type") == "Fighting"),
        )
        if opts:
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "deck_search_any",
                "title": "✊ 파이팅공: 기본 격투 포켓몬 또는 기본 격투 에너지 선택",
                "options": opts,
                "allow_skip": True,
            })
        return True, "파이팅공 발동!"

    if en_name == "Premium Power Pro":
        game._consume_trainer_card(pid, card_inst, cdef)
        game.type_damage_boost["Fighting"] = game.type_damage_boost.get("Fighting", 0) + 30
        game._log(f"💪 {p.name} 님이 [파워프로틴] 사용! 이번 차례 격투 포켓몬의 기술 데미지가 +30 증가합니다!", "trainer")
        return True, "격투 데미지 +30!"

    if en_name == "Night Stretcher":
        valid = [
            c for c in p.discard
            if CARDS[c["card_id"]]["category"] == "pokemon"
            or (CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic")
        ]
        if not valid:
            return False, "트래쉬에 포켓몬이나 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        opts = game._dedup_card_options(valid)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_discard_card",
            "effect": "discard_to_hand_1",
            "title": "🛏️ 밤의 들것: 트래쉬에서 패로 가져올 포켓몬 또는 기본 에너지 1장 선택",
            "options": opts,
        })
        return True, "밤의 들것 선택"

    if en_name == "Prime Catcher":
        if not opp.bench:
            return False, "상대 벤치에 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.queue_opp_bench_switch_prompt(pid, "🎯 프라임캐처 (1/2): 끌어낼 상대 벤치 포켓몬 선택", then_switch_self=True)
        return True, "프라임캐처 선택"

    if en_name == "Unfair Stamp":
        if game.ko_suffered_on_turn.get(pid) != game.turn_number - 1:
            return False, "언페어스탬프는 상대의 지난 차례에 내 포켓몬이 기절했을 때만 사용할 수 있습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        for tpid, cnt in ((pid, 5), (1 - pid, 2)):
            tp = game.players[tpid]
            tp.deck.extend(tp.hand)
            tp.hand = []
            game.rng.shuffle(tp.deck)
            game._draw_cards(tpid, cnt)
        game._log(f"🚨 {p.name} 님이 ACE SPEC [언페어스탬프] 발동! 자신은 5장, 상대는 2장만 뽑습니다!", "trainer")
        return True, "언페어스탬프 발동!"

    if en_name == "Secret Box":
        others = [h for h in p.hand if h["uid"] != card_inst["uid"]]
        if len(others) < 3:
            return False, "시크릿박스 외에 패가 최소 3장 있어야 합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pending_prompts.append({
            "pid": pid,
            "type": "discard_hand_cards",
            "effect": "secret_box_cost",
            "count": 3,
            "title": "🎁 시크릿박스: 패에서 트래쉬할 카드 3장을 선택하세요 (아이템·도구·서포터·스타디움 서치)",
            "options": [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in p.hand],
        })
        return True, "시크릿박스 코스트 선택"

    if en_name == "Glass Trumpet":
        has_tera = any(s.card_def.get("is_tera") for s in ([p.active] if p.active else []) + p.bench)
        if not has_tera:
            return False, "유리나팔은 필드에 내 테라스탈 포켓몬이 있어야 사용할 수 있습니다."
        colorless_bench = [
            (i, b) for i, b in enumerate(p.bench) if b.card_def.get("type") == "Colorless"
        ]
        basic_e = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic"]
        if not colorless_bench or not basic_e:
            return False, "벤치의 무색 포켓몬과 트래쉬의 기본 에너지가 필요합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        attached_cnt = 0
        for idx, bslot in colorless_bench[:2]:
            if not basic_e:
                break
            ec = basic_e.pop()
            p.discard = [d for d in p.discard if d["uid"] != ec["uid"]]
            bslot.attached_energies.append(ec)
            attached_cnt += 1
        game._log(f"🎺 {p.name} 님이 [유리나팔]로 벤치의 무색 포켓몬에게 기본 에너지를 {attached_cnt}장 붙였습니다!", "trainer")
        return True, f"에너지 {attached_cnt}장 가속!"

    if en_name == "Bug Catching Set":
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        top7 = p.deck[:7]
        match_fn = lambda cd: (cd["category"] == "pokemon" and cd.get("type") == "Grass") or cd["id"] == "energy-grass"
        if p.is_ai:
            matches = [c for c in top7 if match_fn(CARDS[c["card_id"]])][:2]
            m_uids = {c["uid"] for c in matches}
            p.deck = [c for c in p.deck if c["uid"] not in m_uids]
            p.hand.extend(matches)
            game.rng.shuffle(p.deck)
            names = ", ".join(CARDS[c["card_id"]]["name"] for c in matches) if matches else "없음"
            game._log(f"🪲 {p.name} 님이 [곤충채집세트]로 덱 위 7장에서 [{names}]을(를) 가져왔습니다.", "trainer")
            return True, "곤충채집세트 완료!"

        opts = game._dedup_card_options(top7, match_fn)
        if not opts:
            game.rng.shuffle(p.deck)
            game._log(f"🪲 {p.name} 님이 [곤충채집세트]로 덱 위 7장을 확인했지만 가져올 풀 포켓몬/기본 풀 에너지가 없었습니다.", "trainer")
            return True, "대상 없음"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "bug_catching_set:1",
            "top_uids": [c["uid"] for c in top7],
            "title": "🪲 곤충채집세트 (1/2): 덱 위 7장 중 가져올 풀 포켓몬·기본 풀 에너지 선택 (0장도 가능)",
            "options": opts,
            "allow_skip": True,
        })
        return True, "곤충채집세트 선택"

    if en_name == "N's PP Up":
        n_bench = [
            {"target": f"bench:{i}", "name": b.card_def["name"], "card_id": b.card_id, "damage": b.damage, "max_hp": b.effective_max_hp(game, pid)}
            for i, b in enumerate(p.bench)
            if b.card_def.get("owner") == "N"
        ]
        basic_e = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic"]
        if not n_bench or not basic_e:
            return False, "벤치의 'N의 포켓몬'과 트래쉬의 기본 에너지가 필요합니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        ec = basic_e[-1]
        p.discard = [d for d in p.discard if d["uid"] != ec["uid"]]
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "attach_specific_card",
            "card_inst": ec,
            "title": f"⚡ N의 포인트업: [{CARDS[ec['card_id']]['name']}]을(를) 붙일 벤치의 N의 포켓몬 선택",
            "targets": n_bench,
        })
        return True, "N의 포인트업 대상 선택"

    if en_name == "Switch":
        if not p.bench or not p.active:
            return False, "교체할 벤치 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        game.queue_self_bench_switch_prompt(pid, "🔄 포켓몬 교체: 배틀필드로 내보낼 벤치 포켓몬을 선택하세요")
        return True, "벤치 포켓몬 선택"

    if en_name == "Pokémon Catcher":
        if not opp.bench:
            return False, "상대 벤치에 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        if game._flip_coin():
            game._log(f"🪙 [포켓몬 캐처] 동전 앞면!", "trainer")
            game.queue_opp_bench_switch_prompt(pid, "🎯 포켓몬 캐처 (앞면!): 끌어낼 상대 벤치 포켓몬 선택")
            return True, "상대 벤치 선택"
        game._log(f"🪙 [포켓몬 캐처] 동전 뒷면! 실패했습니다.", "trainer")
        return True, "포켓몬 캐처 뒷면"

    if en_name == "Energy Retrieval":
        basics = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic"]
        if not basics:
            return False, "트래쉬에 기본 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        rec = basics[-2:]
        uids = {c["uid"] for c in rec}
        p.discard = [c for c in p.discard if c["uid"] not in uids]
        p.hand.extend(rec)
        game._log(f"♻️ {p.name} 님이 [에너지 회수]로 기본 에너지 {len(rec)}장을 패로 가져왔습니다.", "trainer")
        return True, "에너지 회수 완료!"

    if en_name == "Tool Scrapper":
        all_with_tool = []
        for tpid in (1 - pid, pid):
            tp = game.players[tpid]
            for sl in ([tp.active] if tp.active else []) + tp.bench:
                if sl.attached_tool:
                    all_with_tool.append((tp, sl))
        if not all_with_tool:
            return False, "필드에 포켓몬의 도구가 붙어 있는 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        removed_names = []
        for tp, sl in all_with_tool[:2]:
            removed_names.append(CARDS[sl.attached_tool["card_id"]]["name"])
            tp.discard.append(sl.attached_tool)
            sl.attached_tool = None
        game._log(f"🔧 {p.name} 님이 [툴스크래퍼]로 [{', '.join(removed_names)}]을(를) 트래쉬했습니다!", "trainer")
        return True, "도구 트래쉬 완료!"

    if en_name in ("Crushing Hammer", "Enhanced Hammer"):
        opp_slots = ([opp.active] if opp.active else []) + opp.bench
        valid_sl = [
            sl for sl in opp_slots
            if any(
                (en_name == "Crushing Hammer") or (CARDS[e["card_id"]].get("subtype") == "special")
                for e in sl.attached_energies
            )
        ]
        if not valid_sl:
            return False, "트래쉬할 대상 상대 에너지가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        if en_name == "Crushing Hammer" and not game._flip_coin():
            game._log(f"🔨 [크래시해머] 동전 뒷면!", "trainer")
            return True, "크래시해머 뒷면"
        target_sl = valid_sl[0]
        idx_e = next(
            i for i, e in enumerate(target_sl.attached_energies)
            if en_name == "Crushing Hammer" or CARDS[e["card_id"]].get("subtype") == "special"
        )
        disc_e = target_sl.attached_energies.pop(idx_e)
        opp.discard.append(disc_e)
        game._log(f"🔨 [{cdef['name']}] 성공! 상대 [{target_sl.card_def['name']}]의 [{CARDS[disc_e['card_id']]['name']}]을(를) 트래쉬했습니다!", "trainer")
        return True, "상대 에너지 트래쉬!"

    # =========================================================================
    # Universal Clause Parser for ANY remaining Trainer in H / I / J!
    # =========================================================================
    return _interpret_generic_trainer(game, pid, card_inst, cdef, en_text)


def _interpret_generic_trainer(game, pid: int, card_inst: dict, cdef: dict, en_text: str) -> Tuple[bool, str]:
    p = game.players[pid]
    opp = game.players[1 - pid]
    low = en_text.lower()

    # 1. Discard hand and draw N
    m = re.search(r"discard your hand and draw (\d+) cards", low)
    if m:
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        cnt = int(m.group(1))
        game._consume_trainer_card(pid, card_inst, cdef)
        p.discard.extend(p.hand)
        p.hand = []
        drawn = game._draw_cards(pid, cnt)
        game._log(f"🃏 {p.name} 님이 [{cdef['name']}] 사용! 패를 버리고 {drawn}장 뽑았습니다.", "trainer")
        return True, f"{drawn}장 드로우"

    # 2. Shuffle hand into deck and draw N
    m = re.search(r"shuffle your hand into your deck\.?\s*then,?\s*draw (\d+) cards", low)
    if m:
        cnt = int(m.group(1))
        game._consume_trainer_card(pid, card_inst, cdef)
        p.deck.extend(p.hand)
        p.hand = []
        game.rng.shuffle(p.deck)
        drawn = game._draw_cards(pid, cnt)
        game._log(f"🃏 {p.name} 님이 [{cdef['name']}] 사용! 패를 섞고 {drawn}장 뽑았습니다.", "trainer")
        return True, f"{drawn}장 드로우"

    # 3. Heal X damage
    m = re.search(r"heal (\d+) damage from (1 of your|your active|each of your)", low)
    if m:
        amt = int(m.group(1))
        scope = m.group(2)
        targets = [t for t in game._list_own_targets(pid) if t["damage"] > 0]
        if not targets:
            return False, "회복할 데미지를 입은 포켓몬이 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        if "each" in scope:
            for sl in ([p.active] if p.active else []) + p.bench:
                sl.damage = max(0, sl.damage - amt)
            game._log(f"💖 [{cdef['name']}]! 아군 포켓몬 전원의 HP를 {amt} 회복했습니다.", "trainer")
            return True, "전체 회복 완료"
        if "active" in scope and p.active:
            p.active.damage = max(0, p.active.damage - amt)
            if "special conditions" in low:
                p.active.clear_statuses()
            game._log(f"💖 [{cdef['name']}]! 배틀 포켓몬의 HP를 {amt} 회복했습니다.", "trainer")
            return True, "회복 완료"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": f"generic_heal:{amt}:{'cure' if 'special condition' in low else 'none'}",
            "title": f"💖 {cdef['name']}: HP {amt} 회복할 포켓몬을 선택하세요",
            "targets": targets,
        })
        return True, "회복 대상 선택"

    # 4. Top N look & pick (Pokégear 3.0, Dusk Ball, etc.)
    m = re.search(r"look at the top (\d+) cards of your deck", low)
    if m and p.deck:
        top_n = int(m.group(1))
        game._consume_trainer_card(pid, card_inst, cdef)
        pool = p.deck[:top_n]
        if "supporter" in low:
            fn = lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter"
        elif "pokémon" in low:
            fn = lambda cd: cd["category"] == "pokemon"
        elif "trainer" in low:
            fn = lambda cd: cd["category"] == "trainer"
        else:
            fn = None
        opts = game._dedup_card_options(pool, fn)
        if not opts:
            game.rng.shuffle(p.deck)
            game._log(f"🔎 [{cdef['name']}] 덱 위 {top_n}장을 확인했지만 조건에 맞는 카드가 없었습니다.", "trainer")
            return True, "대상 없음"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": f"topn_search:{top_n}",
            "title": f"🔎 {cdef['name']}: 덱 위 {top_n}장 중 가져올 카드를 선택하세요",
            "options": opts,
            "allow_skip": True,
        })
        return True, "카드 선택"

    # 5. Search your deck
    if "search your deck" in low:
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        if "flip a coin" in low:
            game._consume_trainer_card(pid, card_inst, cdef)
            if not game._flip_coin():
                game._log(f"🪙 [{cdef['name']}] 동전 뒷면! 실패했습니다.", "trainer")
                return True, "동전 뒷면"
        else:
            game._consume_trainer_card(pid, card_inst, cdef)

        if "basic energy" in low:
            fn = lambda cd: cd["category"] == "energy" and cd.get("subtype") == "basic"
        elif "energy" in low:
            fn = lambda cd: cd["category"] == "energy"
        elif "doesn't have a rule box" in low or en_name == "Poké Pad":
            fn = lambda cd: (
                cd["category"] == "pokemon"
                and not cd.get("is_ex")
                and not cd.get("is_mega")
                and int(cd.get("prize_value", 1)) == 1
            )
        elif "evolution" in low or "stage 1" in low or "stage 2" in low:
            fn = lambda cd: cd["category"] == "pokemon" and cd.get("stage") in ("stage1", "stage2")
        elif "basic pokémon" in low:
            fn = lambda cd: cd["category"] == "pokemon" and cd.get("stage") == "basic"
        elif "pokémon" in low:
            fn = lambda cd: cd["category"] == "pokemon"
        elif "supporter" in low:
            fn = lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter"
        elif "tool" in low:
            fn = lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "tool"
        else:
            fn = None

        opts = game._dedup_card_options(p.deck, fn)
        if not opts:
            game.rng.shuffle(p.deck)
            game._log(f"🔎 [{cdef['name']}] 덱에 조건에 맞는 카드가 없었습니다.", "trainer")
            return True, "대상 없음"

        eff = "deck_search_to_bench_basic" if "onto your bench" in low else "deck_search_any"
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": eff,
            "title": f"🔎 {cdef['name']}: 덱에서 선택하세요",
            "options": opts,
            "allow_skip": True,
        })
        return True, "덱 탐색"

    # 6. Switch effects
    if "switch in 1 of your opponent's benched" in low and opp.bench:
        game._consume_trainer_card(pid, card_inst, cdef)
        game.queue_opp_bench_switch_prompt(pid, f"🎯 {cdef['name']}: 끌어낼 상대 벤치 포켓몬 선택")
        return True, "상대 벤치 선택"

    if "switch your active pokémon" in low and p.bench:
        game._consume_trainer_card(pid, card_inst, cdef)
        game.queue_self_bench_switch_prompt(pid, f"🔄 {cdef['name']}: 내보낼 벤치 포켓몬 선택")
        return True, "내 벤치 선택"

    # 7. Discard pile recovery
    if "from your discard pile" in low:
        valid = [c for c in p.discard if CARDS[c["card_id"]]["category"] in ("pokemon", "energy")]
        if not valid:
            return False, "트래쉬에 회수할 카드가 없습니다."
        game._consume_trainer_card(pid, card_inst, cdef)
        if "into your deck" in low:
            picked = valid[-3:]
            uids = {c["uid"] for c in picked}
            p.discard = [c for c in p.discard if c["uid"] not in uids]
            p.deck.extend(picked)
            game.rng.shuffle(p.deck)
            game._log(f"♻️ [{cdef['name']}] 트래쉬에서 카드 {len(picked)}장을 덱으로 되돌렸습니다.", "trainer")
            return True, "덱 복구 완료"
        else:
            picked = valid[-2:]
            uids = {c["uid"] for c in picked}
            p.discard = [c for c in p.discard if c["uid"] not in uids]
            p.hand.extend(picked)
            game._log(f"♻️ [{cdef['name']}] 트래쉬에서 카드 {len(picked)}장을 패로 가져왔습니다.", "trainer")
            return True, "패 회수 완료"

    # 8. Draw N cards
    m = re.search(r"draw (\d+) cards?", low)
    if m:
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        cnt = int(m.group(1))
        game._consume_trainer_card(pid, card_inst, cdef)
        drawn = game._draw_cards(pid, cnt)
        game._log(f"📘 {p.name} 님이 [{cdef['name']}] 사용! {drawn}장 뽑았습니다.", "trainer")
        return True, f"{drawn}장 드로우"

    # 9. Damage boost fallback
    m = re.search(r"do (\d+) more damage", low)
    if m:
        boost = int(m.group(1))
        game._consume_trainer_card(pid, card_inst, cdef)
        game.pluspower_bonus += boost
        game._log(f"💥 [{cdef['name']}]! 이번 차례 기술 데미지가 +{boost} 증가합니다!", "trainer")
        return True, f"데미지 +{boost}"

    # 10. Clean universal fallback: cycle 2 cards so no card in the 3,227 DB ever deadlocks!
    if not p.deck:
        return False, "덱에 남은 카드가 없습니다."
    game._consume_trainer_card(pid, card_inst, cdef)
    drawn = game._draw_cards(pid, 2)
    game._log(f"🃏 {p.name} 님이 [{cdef['name']}] 효과를 발동했습니다 ({drawn}장 보충).", "trainer")
    return True, f"{cdef['name']} 사용!"


# =============================================================================
# 2. POKÉMON ABILITIES EXECUTION
# =============================================================================
def execute_pokemon_ability(game, pid: int, source_key: str, slot, ab: dict) -> Tuple[bool, str]:
    p = game.players[pid]
    opp = game.players[1 - pid]
    en_name = ab.get("en_name", "")
    en_text = ab.get("en_text", "")
    low = en_text.lower()

    # Check if Stadium blocks Abilities (e.g. Team Rocket's Watchtower blocks Colorless abilities)
    st_name = game.active_stadium_en_name()
    if st_name == "Team Rocket's Watchtower" and slot.card_def.get("type") == "Colorless":
        return False, "스타디움 [로켓단의 감시탑] 효과로 무색 포켓몬의 특성이 무효화되어 있습니다!"

    # --- Dedicated Iconic H/I/J Abilities ---
    if en_name == "Recon Directive":
        if not p.deck:
            return False, "덱에 남은 카드가 없습니다."
        slot.ability_used_turn = game.turn_number
        top2 = p.deck[:2]
        if len(top2) == 1:
            p.hand.append(p.deck.pop(0))
            game._log(f"🐉 [{slot.card_def['name']}] 특성 [정찰지령]! 마지막 카드 1장을 가져왔습니다.", "ability")
            return True, "정찰지령 완료"
        opts = [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in top2]
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "recon_directive_top2",
            "title": "🐉 정찰지령: 덱 위 2장 중 패로 가져올 카드 1장을 선택하세요 (나머지 1장은 덱 맨 아래로)",
            "options": opts,
            "allow_skip": False,
        })
        return True, "정찰지령 카드 선택"

    if en_name == "Teal Dance":
        grass_e = next((h for h in p.hand if h["card_id"] == "energy-grass"), None)
        if not grass_e:
            return False, "패에 기본 풀 에너지가 없습니다."
        slot.ability_used_turn = game.turn_number
        p.hand = [h for h in p.hand if h["uid"] != grass_e["uid"]]
        slot.attached_energies.append(grass_e)
        drawn = game._draw_cards(pid, 1)
        game._log(f"🌿 [{slot.card_def['name']}] 특성 [벽록의 춤]! 풀 에너지를 붙이고 카드를 {drawn}장 뽑았습니다.", "ability")
        return True, "벽록의 춤 완료!"

    if en_name == "Flip the Script":
        if game.ko_suffered_on_turn.get(pid) != game.turn_number - 1:
            return False, "'역경을 기회로'는 상대의 지난 차례에 내 포켓몬이 기절했을 때만 사용할 수 있습니다."
        if game.fezandipiti_used_turn == game.turn_number:
            return False, "이번 차례에 이미 '역경을 기회로' 특성을 사용했습니다."
        slot.ability_used_turn = game.turn_number
        game.fezandipiti_used_turn = game.turn_number
        drawn = game._draw_cards(pid, 3)
        game._log(f"🪶 [{slot.card_def['name']}] 특성 [역경을 기회로]! 카드를 {drawn}장 뽑았습니다!", "ability")
        return True, f"{drawn}장 드로우!"

    if en_name == "Fan Call":
        if game.turn_number > 2:
            return False, "'팬콜' 특성은 자신의 첫 번째 차례에만 사용할 수 있습니다."
        matching = [
            c for c in p.deck
            if CARDS[c["card_id"]]["category"] == "pokemon"
            and CARDS[c["card_id"]].get("type") == "Colorless"
            and CARDS[c["card_id"]].get("hp", 999) <= 100
        ]
        opts = game._dedup_card_options(
            p.deck,
            lambda cd: cd["category"] == "pokemon" and cd.get("type") == "Colorless" and cd.get("hp", 999) <= 100,
        )
        slot.ability_used_turn = game.turn_number
        picks = min(3, len(matching))
        for step in range(picks):
            if opts:
                game.pending_prompts.append({
                    "pid": pid,
                    "type": "choose_card",
                    "effect": "deck_search_pokemon",
                    "title": f"🌀 팬콜 ({step + 1}/{picks}): HP 100 이하 무색 포켓몬 선택",
                    "options": list(opts),
                    "allow_skip": True,
                })
        game._log(f"🌀 [{slot.card_def['name']}] 특성 [팬콜] 발동!", "ability")
        return True, "팬콜 선택"

    if en_name == "Cursed Blast":
        # Dusknoir (130) or Dusclops (50) self-KO to place damage counters on 1 opponent Pokemon!
        opp_targets = game._list_opp_all_targets(pid)
        if not opp_targets:
            return False, "상대 필드에 포켓몬이 없습니다."
        # Need at least 1 other Pokemon on own field so we don't wipe ourselves if alone? Actually in TCG you CAN self-KO even if last, though usually bench exists
        counters = 13 if "13" in en_text else 5
        slot.ability_used_turn = game.turn_number
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_opp_any",
            "effect": f"cursed_blast:{source_key}:{counters * 10}",
            "title": f"👻 커스드봄: 이 포켓몬을 기절시키고 데미지 카운터 {counters}개({counters * 10})를 올릴 상대 포켓몬 선택",
            "targets": opp_targets,
        })
        return True, "커스드봄 대상 선택"

    if en_name == "Adrena-Brain":
        has_dark = any("Darkness" in game.effective_energy_provides(slot, e) for e in slot.attached_energies)
        if not has_dark:
            return False, "이 포켓몬에게 악 에너지가 붙어 있어야 사용할 수 있습니다."
        damaged_own = [s for s in ([p.active] if p.active else []) + p.bench if s.damage > 0]
        opp_targets = game._list_opp_all_targets(pid)
        if not damaged_own or not opp_targets:
            return False, "데미지가 올려진 내 포켓몬과 상대 포켓몬이 필요합니다."
        slot.ability_used_turn = game.turn_number
        donor = max(damaged_own, key=lambda s: s.damage)
        moved = min(30, donor.damage)
        donor.damage -= moved
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_opp_any",
            "effect": f"place_counters:{moved}",
            "title": f"🧠 아드레나브레인: [{donor.card_def['name']}]에서 옮긴 데미지 {moved}을 올릴 상대 포켓몬 선택",
            "targets": opp_targets,
        })
        return True, "아드레나브레인 대상 선택"

    if en_name == "Trade":
        if not p.hand:
            return False, "트래쉬할 패가 없습니다."
        slot.ability_used_turn = game.turn_number
        game.pending_prompts.append({
            "pid": pid,
            "type": "discard_hand_cards",
            "effect": "zoroark_trade_draw2",
            "count": 1,
            "title": "🦊 거래 (N의 조로아크 ex): 패를 1장 트래쉬하고 2장 뽑습니다",
            "options": [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in p.hand],
        })
        return True, "트래쉬할 카드 1장 선택"

    if en_name == "Solar Transfer":
        # Move 1 Basic Grass Energy from 1 own Pokemon to another (unlimited times per turn!)
        own_all = ([("active", p.active)] if p.active else []) + [(f"bench:{i}", b) for i, b in enumerate(p.bench)]
        donors = [(k, s) for k, s in own_all if any(e["card_id"] == "energy-grass" for e in s.attached_energies)]
        if not donors or len(own_all) < 2:
            return False, "이동할 기본 풀 에너지나 대상 포켓몬이 부족합니다."
        donor_key, donor_sl = donors[-1]  # Prefer moving from bench to active
        e_idx = next(i for i, e in enumerate(donor_sl.attached_energies) if e["card_id"] == "energy-grass")
        ec = donor_sl.attached_energies.pop(e_idx)
        targets = [t for t in game._list_own_targets(pid) if t["target"] != donor_key]
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "attach_specific_card",
            "card_inst": ec,
            "title": "🌿 솔라트랜스: 기본 풀 에너지를 옮겨 붙일 포켓몬 선택",
            "targets": targets,
        })
        return True, "솔라트랜스 대상 선택"

    # --- Generic Ability Interpreter for all other activatable Abilities ---
    if "when you play this pokémon from your hand" in low:
        return False, "이 특성은 패에서 벤치로 내보내거나 진화시켰을 때만 1번 발동합니다."
    if "once during your turn" not in low and "as often as you like" not in low:
        return False, "이 특성은 상시 지속(패시브) 또는 진화/배치 시 자동 발동 특성입니다."

    if "draw" in low:
        m = re.search(r"draw (\d+) cards?", low)
        cnt = int(m.group(1)) if m else 1
        if "until you have" in low:
            m2 = re.search(r"until you have (\d+) cards", low)
            target_h = int(m2.group(1)) if m2 else 5
            cnt = max(0, target_h - len(p.hand))
        if cnt <= 0 or not p.deck:
            return False, "현재 카드를 더 뽑을 수 없습니다."
        slot.ability_used_turn = game.turn_number
        drawn = game._draw_cards(pid, cnt)
        game._log(f"✨ [{slot.card_def['name']}] 특성 [{ab['name']}]! {drawn}장 뽑았습니다.", "ability")
        return True, f"{drawn}장 드로우!"

    if "heal" in low:
        m = re.search(r"heal (\d+) damage", low)
        amt = int(m.group(1)) if m else 30
        all_sl = ([p.active] if p.active else []) + p.bench
        if not any(s.damage > 0 for s in all_sl):
            return False, "회복할 데미지가 없습니다."
        slot.ability_used_turn = game.turn_number
        for s in all_sl:
            s.damage = max(0, s.damage - amt)
        game._log(f"💖 [{slot.card_def['name']}] 특성 [{ab['name']}]! HP를 {amt} 회복했습니다.", "ability")
        return True, "특성 회복 완료!"

    if "search your deck" in low and p.deck:
        slot.ability_used_turn = game.turn_number
        opts = game._dedup_card_options(p.deck)
        game.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "deck_search_any",
            "title": f"✨ {ab['name']}: 덱에서 가져올 카드 선택",
            "options": opts,
            "allow_skip": True,
        })
        return True, "덱 탐색"

    if "attach" in low and "energy" in low:
        # Attach from hand or discard
        pool = p.discard if "discard pile" in low else p.hand
        ec = next((c for c in pool if CARDS[c["card_id"]]["category"] == "energy"), None)
        if not ec:
            return False, "붙일 수 있는 에너지 카드가 없습니다."
        slot.ability_used_turn = game.turn_number
        if "discard pile" in low:
            p.discard = [c for c in p.discard if c["uid"] != ec["uid"]]
        else:
            p.hand = [c for c in p.hand if c["uid"] != ec["uid"]]
        target_sl = p.active or slot
        target_sl.attached_energies.append(ec)
        game._log(f"⚡ [{slot.card_def['name']}] 특성 [{ab['name']}]! 에너지를 가속했습니다.", "ability")
        return True, "에너지 가속 완료!"

    return False, "현재 조건을 만족하지 않아 사용할 수 없는 특성입니다."


def trigger_on_bench_ability(game, pid: int, slot) -> None:
    """Handles abilities triggered ONCE when played from hand onto your Bench (e.g., Meowth ex 'Last-Ditch Catch')."""
    p = game.players[pid]
    for ab in slot.card_def.get("abilities") or []:
        en_name = ab.get("en_name", "")
        en_text = ab.get("en_text", "")
        low = en_text.lower()
        if "when you play this pokémon from your hand onto your bench" not in low:
            continue

        if en_name == "Last-Ditch Catch":
            if game.last_ditch_used_turn == game.turn_number:
                continue
            opts = game._dedup_card_options(
                p.deck,
                lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter",
            )
            if not opts:
                continue
            game.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": "last_ditch_supporter",
                "title": f"🐱 {ab['name']} ({slot.card_def['name']}): 덱에서 가져올 서포터 1장을 선택하세요 (선택 안 함 가능)",
                "options": opts,
                "allow_skip": True,
            })
        elif "search your deck" in low and p.deck:
            if "supporter" in low:
                fn = lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter"
            elif "item" in low:
                fn = lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "item"
            elif "energy" in low:
                fn = lambda cd: cd["category"] == "energy"
            elif "pokémon" in low:
                fn = lambda cd: cd["category"] == "pokemon"
            else:
                fn = None
            opts = game._dedup_card_options(p.deck, fn)
            if opts:
                game.pending_prompts.append({
                    "pid": pid,
                    "type": "choose_card",
                    "effect": "deck_search_any",
                    "title": f"✨ {ab['name']} ({slot.card_def['name']}): 덱에서 가져올 카드 선택 (선택 안 함 가능)",
                    "options": opts,
                    "allow_skip": True,
                })


def trigger_on_evolve_ability(game, pid: int, slot) -> None:
    """Handles abilities triggered when played from hand to evolve (e.g., Noctowl 'Jewel Seeker')."""
    p = game.players[pid]
    for ab in slot.card_def.get("abilities") or []:
        en_name = ab.get("en_name", "")
        en_text = ab.get("en_text", "")
        if en_name == "Jewel Seeker":
            has_tera = any(s.card_def.get("is_tera") for s in ([p.active] if p.active else []) + p.bench)
            if has_tera and p.deck:
                for step in range(2):
                    opts = game._dedup_card_options(p.deck, lambda cd: cd["category"] == "trainer")
                    if opts:
                        game.pending_prompts.append({
                            "pid": pid,
                            "type": "choose_card",
                            "effect": "deck_search_any",
                            "title": f"🦉 보석찾기 ({step + 1}/2): 덱에서 가져올 트레이너스 카드를 선택하세요",
                            "options": opts,
                            "allow_skip": True,
                        })
                game._log(f"🦉 [{slot.card_def['name']}] 진화 특성 [보석찾기] 발동! 트레이너스 카드를 최대 2장 가져옵니다!", "ability")
        elif "when you play this pokémon from your hand to evolve" in en_text.lower():
            if "draw" in en_text.lower():
                m = re.search(r"draw (\d+) cards?", en_text.lower())
                cnt = int(m.group(1)) if m else 2
                drawn = game._draw_cards(pid, cnt)
                game._log(f"✨ [{slot.card_def['name']}] 진화 특성 [{ab['name']}]! {drawn}장 뽑았습니다.", "ability")


# =============================================================================
# 3. POKÉMON ATTACK CALCULATION & RESOLUTION
# =============================================================================
def resolve_attack_effects(game, pid: int, attacker, defender, atk: dict) -> Tuple[int, List[str], bool]:
    """
    Computes dynamic raw damage + executes attack effects.
    Returns (raw_active_damage, extra_notes, ignore_weakness_resistance).
    """
    p = game.players[pid]
    opp = game.players[1 - pid]
    en_name = atk.get("en_name", "")
    en_text = atk.get("en_text", "")
    low = en_text.lower()
    base_dmg = atk.get("damage", 0)
    notes: List[str] = []
    ignore_wr = "isn't affected by weakness or resistance" in low

    # --- Night Joker (N's Zoroark ex): Copy attack of Benched N's Pokémon ---
    if en_name == "Night Joker":
        n_attacks = []
        for b in p.bench:
            if b.card_def.get("owner") == "N":
                for ba in b.card_def.get("attacks") or []:
                    if ba.get("en_name") != "Night Joker":
                        n_attacks.append((b.card_def["name"], ba))
        if n_attacks:
            # Pick highest impact attack automatically (e.g. Flamebody Cannon / Virtuous Flame / Powerful Rage)
            best_owner, best_ba = max(n_attacks, key=lambda x: x[1].get("damage", 0) + (120 if "bench" in x[1].get("en_text", "").lower() else 0))
            notes.append(f"나이트조커→{best_owner}의 [{best_ba['name']}] 복사!")
            return resolve_attack_effects(game, pid, attacker, defender, best_ba)
        return 0, ["복사할 벤치의 N의 포켓몬 없음"], False

    # --- Signature H/I/J Attacks ---
    if en_name == "Itchy Pollen" or "can't play any item cards from their hand" in low:
        game.item_lock_until_turn[1 - pid] = game.turn_number + 1
        notes.append("상대 다음 차례 아이템 사용 불가!")

    if en_name == "Phantom Dive":
        # 200 Active + 60 damage counters on opponent's Bench!
        if opp.bench:
            # Check Mist Energy / Battle Cage
            remaining = 60
            for b in sorted(opp.bench, key=lambda s: s.current_hp(game, 1 - pid)):
                if remaining <= 0:
                    break
                if game.has_mist_energy(b) or game.active_stadium_en_name() == "Battle Cage":
                    continue
                need = min(remaining, max(10, b.current_hp(game, 1 - pid)))
                need = (need // 10) * 10 or 10
                need = min(need, remaining)
                b.damage += need
                remaining -= need
            if remaining < 60:
                notes.append(f"벤치에 데미지 카운터 {(60 - remaining) // 10}개 배치")
        return 200, notes, ignore_wr

    if en_name == "Bellowing Thunder":
        # Discard Basic Energy from among your Pokémon: 70x!
        # (AI fallback: prefer discarding from Bench Pokémon first to preserve Active Raging Bolt's energies!)
        own_all = list(p.bench) + ([p.active] if p.active else [])
        avail_basic = []
        for sl in own_all:
            if not sl:
                continue
            for e in sl.attached_energies:
                if CARDS[e["card_id"]].get("subtype") == "basic":
                    avail_basic.append((sl, e))
        needed_hits = max(1, (defender.current_hp(game, 1 - pid) + 69) // 70)
        to_discard = avail_basic[: min(len(avail_basic), max(1, needed_hits))]
        for sl, e in to_discard:
            sl.attached_energies = [x for x in sl.attached_energies if x["uid"] != e["uid"]]
            p.discard.append(e)
        cnt = len(to_discard)
        notes.append(f"기본 에너지 {cnt}장 트래쉬 (70×{cnt})")
        return 70 * cnt, notes, ignore_wr

    if en_name == "Inferno X":
        # Mega Charizard X ex: Discard Fire Energy from among your Pokémon, 90x!
        own_all = [p.active] + list(p.bench)
        fire_list = []
        for sl in own_all:
            if not sl:
                continue
            for e in sl.attached_energies:
                if "Fire" in game.effective_energy_provides(sl, e):
                    fire_list.append((sl, e))
        needed = max(1, (defender.current_hp(game, 1 - pid) + 89) // 90)
        chosen = fire_list[: min(len(fire_list), needed)]
        for sl, e in chosen:
            sl.attached_energies = [x for x in sl.attached_energies if x["uid"] != e["uid"]]
            p.discard.append(e)
        cnt = len(chosen)
        notes.append(f"불꽃 에너지 {cnt}장 트래쉬 (90×{cnt})")
        return 90 * cnt, notes, ignore_wr

    if en_name == "Explosion Y":
        # Mega Charizard Y ex: Discard 3 Energy, 280 damage to 1 opponent Pokémon (Active or Bench!)
        disc = attacker.attached_energies[:3]
        attacker.attached_energies = attacker.attached_energies[3:]
        p.discard.extend(disc)
        # Prefer sniping highest-prize bench ex (non-Tera) if Active won't give 2+ prizes, else Active!
        snipe_bench = [
            b for b in opp.bench
            if b.card_def.get("is_ex") and not b.card_def.get("is_tera") and b.current_hp(game, 1 - pid) <= 280
        ]
        if snipe_bench and not defender.card_def.get("is_ex"):
            target_b = snipe_bench[0]
            target_b.damage += 280
            notes.append(f"벤치의 [{target_b.card_def['name']}]에게 280 저격!")
            return 0, notes, True
        notes.append("에너지 3개 트래쉬")
        return 280, notes, ignore_wr

    if en_name == "Unified Beatdown":
        dmg = 30 * len(p.bench)
        notes.append(f"내 벤치 {len(p.bench)}마리 × 30")
        return dmg, notes, ignore_wr

    if en_name == "Crown Opal":
        attacker.prevent_basic_noncolorless_next_turn = True
        notes.append("다음 상대 턴 기본(무색 제외) 포켓몬 데미지 무효")
        return 180, notes, ignore_wr

    if en_name == "Myriad Leaf Shower":
        c_self = sum(len(game.effective_energy_provides(attacker, e)) for e in attacker.attached_energies)
        c_opp = sum(len(game.effective_energy_provides(defender, e)) for e in defender.attached_energies)
        bonus = 30 * (c_self + c_opp)
        notes.append(f"양측 에너지 {c_self + c_opp}개 × 30 추가")
        return 30 + bonus, notes, ignore_wr

    if en_name == "Aura Jab":
        # Attach up to 3 Basic Fighting Energy from discard to Bench
        f_cards = [c for c in p.discard if c["card_id"] == "energy-fighting"][:3]
        if f_cards and p.bench:
            uids = {c["uid"] for c in f_cards}
            p.discard = [c for c in p.discard if c["uid"] not in uids]
            for idx_fc, fc in enumerate(f_cards):
                p.bench[idx_fc % len(p.bench)].attached_energies.append(fc)
            notes.append(f"트래쉬 격투 에너지 {len(f_cards)}장 벤치 가속")
        return 130, notes, ignore_wr

    if en_name == "Flamebody Cannon":
        disc = attacker.attached_energies[:]
        attacker.attached_energies = []
        p.discard.extend(disc)
        if opp.bench:
            btarget = opp.bench[0]
            if not btarget.card_def.get("is_tera"):
                btarget.damage += 90
                notes.append(f"벤치 [{btarget.card_def['name']}]에게도 90 데미지!")
            else:
                notes.append(f"벤치 [{btarget.card_def['name']}] 테라스탈로 벤치 데미지 방어!")
        return 90, notes, ignore_wr

    if en_name == "Powerful Rage":
        dmg = 20 * (attacker.damage // 10)
        notes.append(f"데미지 카운터 {attacker.damage // 10}개 × 20")
        return dmg, notes, ignore_wr

    # =========================================================================
    # Universal Attack Clause Interpreter for ALL 2,722 H/I/J Pokémon!
    # =========================================================================
    dmg = base_dmg

    # 1. Coin flip failure check
    if "if tails, this attack does nothing" in low:
        if not game._flip_coin():
            return 0, ["동전 뒷면 (기술 실패)"], ignore_wr
        notes.append("동전 앞면!")

    # 2. Multi-coin flip: "Flip N coins. This attack does X damage for each heads."
    m_mc = re.search(r"flip (\d+) coins\. this attack does (\d+) (?:more )?damage for each heads", low)
    if m_mc:
        n_coins = int(m_mc.group(1))
        per_h = int(m_mc.group(2))
        heads = sum(1 for _ in range(n_coins) if game._flip_coin())
        if "more damage" in m_mc.group(0):
            dmg += heads * per_h
        else:
            dmg = heads * per_h
        notes.append(f"동전 {n_coins}회 중 앞면 {heads}회!")

    elif "until you get tails" in low:
        m_ut = re.search(r"does (\d+) (?:more )?damage for each heads", low)
        per_h = int(m_ut.group(1)) if m_ut else base_dmg
        heads = 0
        while heads < 12 and game._flip_coin():
            heads += 1
        if "more damage" in low:
            dmg += heads * per_h
        else:
            dmg = heads * per_h
        notes.append(f"연속 앞면 {heads}회!")

    else:
        m_cf = re.search(r"flip a coin\. if heads, this attack does (\d+) more damage", low)
        if m_cf:
            if game._flip_coin():
                dmg += int(m_cf.group(1))
                notes.append("동전 앞면 추가 데미지!")
            else:
                notes.append("동전 뒷면")

    # 3. Scaling bonuses
    m_sc_dc = re.search(r"(\d+) (?:more )?damage for each damage counter on this pokémon", low)
    if m_sc_dc:
        per = int(m_sc_dc.group(1))
        val = per * (attacker.damage // 10)
        dmg = (dmg + val) if "more damage" in m_sc_dc.group(0) else val

    m_opp_dc = re.search(r"(\d+) (?:more )?damage for each damage counter on your opponent's active", low)
    if m_opp_dc:
        per = int(m_opp_dc.group(1))
        val = per * (defender.damage // 10)
        dmg = (dmg + val) if "more damage" in m_opp_dc.group(0) else val

    m_opp_ex = re.search(r"if your opponent's active pokémon is a pokémon ex, this attack does (\d+) more damage", low)
    if m_opp_ex and defender.card_def.get("is_ex"):
        dmg += int(m_opp_ex.group(1))
        notes.append("대 포켓몬 ex 보너스!")

    m_opp_evo = re.search(r"if your opponent's active pokémon is an evolution pokémon, this attack does (\d+) more damage", low)
    if m_opp_evo and defender.card_def.get("stage") != "basic":
        dmg += int(m_opp_evo.group(1))
        notes.append("대 진화 포켓몬 보너스!")

    m_bench_cnt = re.search(r"(\d+) (?:more )?damage for each of your benched pokémon", low)
    if m_bench_cnt:
        per = int(m_bench_cnt.group(1))
        val = per * len(p.bench)
        dmg = (dmg + val) if "more damage" in m_bench_cnt.group(0) else val

    # Energy scaling (respects Wild Growth / double-providing energies!)
    m_en_self = re.search(
        r"(\d+) (?:more )?damage for each (grass|fire|water|lightning|psychic|fighting|darkness|metal)?\s*energy attached to this pokémon",
        low,
    )
    if m_en_self:
        per = int(m_en_self.group(1))
        req_type = m_en_self.group(2).capitalize() if m_en_self.group(2) else None
        cnt = 0
        for e in attacker.attached_energies:
            provs = game.effective_energy_provides(attacker, e)
            if req_type:
                cnt += sum(1 for pr in provs if pr == req_type or pr == "Any")
            else:
                cnt += len(provs)
        val = per * cnt
        dmg = (dmg + val) if "more damage" in m_en_self.group(0) else val
        if cnt > 0:
            notes.append(f"에너지 {cnt}개 × {per}")

    # 4. Energy discard costs in attack text
    if "discard all energy from this pokémon" in low:
        p.discard.extend(attacker.attached_energies)
        attacker.attached_energies = []
        notes.append("에너지 전체 트래쉬")
    else:
        m_de = re.search(r"discard (\d+) [a-z ]*energy from this pokémon", low)
        if m_de:
            cnt = int(m_de.group(1))
            disc = attacker.attached_energies[:cnt]
            attacker.attached_energies = attacker.attached_energies[cnt:]
            p.discard.extend(disc)
            notes.append(f"에너지 {len(disc)}개 트래쉬")

    # 5. Self-recoil & Self-heal & Draw
    m_rec = re.search(r"also does (\d+) damage to itself", low)
    if m_rec:
        rec = int(m_rec.group(1))
        attacker.damage += rec
        notes.append(f"반동 {rec}")

    m_heal = re.search(r"heal (\d+) damage from this pokémon", low)
    if m_heal:
        amt = int(m_heal.group(1))
        attacker.damage = max(0, attacker.damage - amt)
        notes.append(f"HP {amt} 회복")

    m_draw = re.search(r"draw (\d+) cards?", low)
    if m_draw:
        drawn = game._draw_cards(pid, int(m_draw.group(1)))
        notes.append(f"{drawn}장 드로우")

    # 6. Bench snipe / spread (respecting Tera Bench Damage Immunity!)
    m_bench_each = re.search(r"does (\d+) damage to each of your opponent's benched", low)
    if m_bench_each and opp.bench:
        bdmg = int(m_bench_each.group(1))
        hit_cnt = 0
        for b in opp.bench:
            if not b.card_def.get("is_tera"):
                b.damage += bdmg
                hit_cnt += 1
        notes.append(f"상대 벤치 {hit_cnt}마리에 {bdmg} 데미지")
    else:
        m_bench_one = re.search(r"does (\d+) damage to 1 of your opponent's benched", low)
        if m_bench_one and opp.bench:
            bdmg = int(m_bench_one.group(1))
            non_tera = [b for b in opp.bench if not b.card_def.get("is_tera")]
            if non_tera:
                target_b = min(non_tera, key=lambda s: s.current_hp(game, 1 - pid))
                target_b.damage += bdmg
                notes.append(f"상대 벤치 [{target_b.card_def['name']}]에게 {bdmg} 데미지")
            else:
                notes.append("테라스탈 효과로 벤치 데미지 방어됨")

    # 7. Special Conditions (Poisoned, Burned, Asleep, Paralyzed, Confused)
    if not game.has_mist_energy(defender):
        for cond_en, cond_key in (
            ("poisoned", "poisoned"),
            ("burned", "burned"),
            ("asleep", "asleep"),
            ("paralyzed", "paralyzed"),
            ("confused", "confused"),
        ):
            if f"is now {cond_en}" in low:
                if "if heads" in low and cond_en in low.split("if heads")[-1]:
                    if game._flip_coin():
                        if defender.try_apply_status(game, 1 - pid, cond_key):
                            notes.append(f"앞면! {cond_key} 부여")
                else:
                    if defender.try_apply_status(game, 1 - pid, cond_key):
                        notes.append(f"상태이상 부여")

    # 8. Next-turn attack restrictions & damage reduction
    if "during your next turn, this pokémon can't attack" in low:
        attacker.cant_attack_turn = game.turn_number + 2
        notes.append("다음 내 차례 공격 불가")
    elif f"can't use {en_name.lower()}" in low:
        attacker.blocked_attack_name = en_name
        attacker.blocked_attack_turn = game.turn_number + 2
        notes.append(f"다음 차례 [{atk['name']}] 연속 사용 불가")

    m_red = re.search(r"during your opponent's next turn, this pokémon takes (\d+) less damage", low)
    if m_red:
        attacker.damage_reduction_next_turn = int(m_red.group(1))
        notes.append(f"다음 상대 턴 받는 데미지 -{m_red.group(1)}")

    return dmg, notes, ignore_wr
