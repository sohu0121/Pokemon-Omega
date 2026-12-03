#!/usr/bin/env python3
"""
Matches all 3,227 cards in data/hij_cards.json with official Pokémon Korea cards
scraped into ko_official_cards.json, populating:
- image_ko / image_ko_large (official Korean card scan URLs from pokemoncard.co.kr)
- image_en / image_en_large (original English card scan URLs preserved)
- Official Korean edition card names, ability names/texts, attack names/texts, and trainer/energy texts
while preserving en_name / en_text for deterministic rules engine execution.
"""

import json
import pathlib
import re
from typing import Dict, List, Optional, Tuple

KO_FILE = pathlib.Path("/Users/kyuhyeon/.gemini/antigravity/brain/c4d669f6-d65a-4f73-8475-ed4370fd4bb3/scratch/ko_official_cards.json")
PROJECT_DIR = pathlib.Path("/Users/kyuhyeon/.gemini/antigravity/scratch/pokemon-tcg-online")
HIJ_FILE = PROJECT_DIR / "data" / "hij_cards.json"

# English set_id -> corresponding Korean set_symbol(s)
EN_TO_KO_SETS: Dict[str, set] = {
    "sv5": {"SV5K", "SV5M", "SVHK", "SVHM", "promo"},
    "sv6": {"SV5a", "SV6", "promo"},
    "sv6pt5": {"SV6a", "promo"},
    "sv7": {"SV7", "SVLN", "SVLS", "promo"},
    "sv8": {"SV7a", "SV8", "promo"},
    "sv8pt5": {"SV8a", "SVM", "promo"},
    "sv9": {"SV9", "promo"},
    "sv10": {"SV9a", "SV10", "SVOD", "SVOM", "promo"},
    "zsv10pt5": {"SV11B", "promo"},
    "rsv10pt5": {"SV11W", "promo"},
    "me1": {"M1L", "M1S", "MBG", "MBD", "promo"},
    "me2": {"M2", "promo"},
    "me2pt5": {"M2a", "MC", "promo"},
    "me3": {"M3", "promo"},
    "me4": {"M4", "promo"},
    "me5": {"M5", "promo"},
    "me55": {"M6", "M6a", "MA", "promo"},
    "me6": {"M6a", "M6", "promo"},
    "svp": {"promo", "SV8a", "MC", "M2a", "SVM"},
    "sve": {None, "SVHK", "SVHM", "MC", "SVM"},
}


# Exact official Pokémon Korea Trainer / Energy names (overrides any rough English-to-Korean guess)
EN_TRAINER_TO_OFFICIAL_KO: Dict[str, str] = {
    "Buddy-Buddy Poffin": "절친 포핀",
    "Crispin": "하솔",
    "Bug Catching Set": "곤충채집세트",
    "Fighting Gong": "파이팅공",
    "Premium Power Pro": "파워프로틴",
    "Firebreather": "불놀이꾼",
    "Tera Orb": "테라스탈오브",
    "Precious Trolley": "프레셔스 캐리",
    "Grand Tree": "위대한 거목",
    "Lively Stadium": "익사이팅 스타디움",
    "Gravity Mountain": "그래비티 마운틴",
    "Perilous Jungle": "위험한 밀림",
    "Festival Grounds": "축제회장",
    "Ancient Booster Energy Capsule": "부스트에너지 고대",
    "Future Booster Energy Capsule": "부스트에너지 미래",
    "Scoop Up Cyclone": "포켓몬 회수 사이클론",
    "Scramble Switch": "스크램블 스위치",
    "Battle Cage": "배틀 콜로세움",
    "Punk Helmet": "펑크멧",
    "Wally's Compassion": "민진의 헤아림",
    "Bianca's Devotion": "벨의 진심",
    "Morty's Conviction": "유빈의 확신",
    "Cyrano": "시아노",
    "Clemont's Quick Wit": "시트론의 재치",
    "Jasmine's Gaze": "규리의 눈빛",
    "Kofu": "곤포",
    "Hassel": "팔자크",
    "Eri": "비파",
    "Lacey": "타로",
    "Amulet of Hope": "희망의 애뮬렛",
    "Energy Search Pro": "에너지 전송 PRO",
    "Risky Ruins": "위험한 폐허",
    "Surfing Beach": "파도타기 비치",
    "Mystery Garden": "미스터리 가든",
    "Grimsley's Move": "블래리의 한 수",
    "Dizzying Valley": "현기증 계곡",
    "Jumbo Ice Cream": "점보 아이스",
    "Sacred Charm": "성스러운 부적",
    "Iron Defender": "아이언 디펜드업",
    "Repel": "벌레회피스프레이",
    "Strange Timepiece": "괴상한 시계",
    "Accompanying Flute": "향연피리",
    "Handheld Fan": "핸디 서큘레이터",
    "Bravery Charm": "용기의부적",
    "Gravity Gemstone": "중력구슬",
    "Miracle Headset": "미라클인터컴",
    "Deduction Kit": "추리세트",
    "Awakening Drum": "각성의 드럼",
    "Boxed Order": "주문박스",
    "Explorer's Guidance": "탐험가의 선도",
    "Reboot Pod": "리부트 포드",
    "Hand Trimmer": "핸드 트리머",
    "Heavy Baton": "헤비 배턴",
    "Hero's Cape": "히어로 망토",
    "Full Metal Lab": "풀메탈 랩",
    "Rescue Board": "긴급 보드",
    "Neo Upper Energy": "네오 어퍼 에너지",
    "Maximum Belt": "맥시멈 벨트",
    "Prime Catcher": "프라임 캐처",
    "Unfair Stamp": "언페어 스탬프",
    "Counter Gain": "카운터 게인",
    "Night Stretcher": "밤의 들것",
    "Boss's Orders": "보스의 지령",
    "Lillie's Determination": "릴리에의 결심",
    "Rare Candy": "이상한사탕",
    "Switch": "포켓몬 교체",
    "Ultra Ball": "하이퍼볼",
    "Air Balloon": "풍선",
    "Glass Trumpet": "유리나팔",
    "N's PP Up": "N의 포인트업",
    "Jamming Tower": "재밍타워",
    "Judge": "저지맨",
    "Energy Retrieval": "에너지 회수",
    "Carmine": "시유",
    "Luminous Energy": "루미너스 에너지",
    "Area Zero Underdepths": "제로의 대공동",
    "Briar": "브라이어",
    "Sparkling Crystal": "반짝이는 결정",
    "Jet Energy": "제트 에너지",
    "N's Castle": "N의 성",
}


def norm_name(s: str) -> str:
    return re.sub(r"[\s·・\-_'’\"「」()]+", "", (s or "").lower())


def norm_dmg(d: str) -> str:
    s = (d or "").strip().replace("x", "×").replace("X", "×")
    return s


def rarity_tier(en_rarity: str) -> int:
    r = (en_rarity or "").lower()
    if "special illustration" in r or "hyper" in r:
        return 3
    if "illustration" in r or "ultra" in r:
        return 2
    return 1


def ko_rarity_tier(pnum: str) -> int:
    p = (pnum or "").upper()
    if "SAR" in p or "UR" in p or "MUR" in p or "BWR" in p:
        return 3
    if "AR" in p or "SR" in p or "CHR" in p or "SSR" in p:
        return 2
    return 1


def score_match(en_card: dict, ko_card: dict) -> int:
    score = 0
    en_cat = en_card["category"]
    ko_is_pkm = ko_card.get("hp") is not None

    if en_cat == "pokemon" and not ko_is_pkm:
        return -1000
    if en_cat != "pokemon" and ko_is_pkm:
        return -1000

    # Regulation mark match
    en_rm = en_card.get("regulation_mark")
    ko_rm = ko_card.get("regulation_mark")
    if en_rm in ("H", "I", "J") and ko_rm in ("H", "I", "J"):
        if en_rm == ko_rm:
            score += 30
        else:
            score -= 10

    # Set correspondence
    expected_sets = EN_TO_KO_SETS.get(en_card.get("set_id", ""), set())
    if ko_card.get("set_symbol") in expected_sets:
        score += 45

    # Normalized Korean name match
    n_en = norm_name(en_card.get("name", ""))
    n_ko = norm_name(ko_card.get("name", ""))
    if n_en and n_en == n_ko:
        score += 120
    elif n_en and n_ko and (n_en in n_ko or n_ko in n_en):
        score += 40

    if en_cat == "pokemon":
        # HP match is super strong
        if en_card.get("hp") == ko_card.get("hp"):
            score += 55
        else:
            return -500

        # Type match
        if ko_card.get("type") and en_card.get("type") == ko_card.get("type"):
            score += 30
        elif ko_card.get("type") and en_card.get("type") != ko_card.get("type"):
            return -500

        # Retreat cost match
        if en_card.get("retreat_cost") == ko_card.get("retreat_cost"):
            score += 15

        # Attack count, damages, and costs match!
        en_atks = en_card.get("attacks") or []
        ko_atks = ko_card.get("attacks") or []
        if len(en_atks) == len(ko_atks):
            score += 25
            en_dmgs = [norm_dmg(a.get("damage_raw", "")) for a in en_atks]
            ko_dmgs = [norm_dmg(a.get("damage_raw", "")) for a in ko_atks]
            if en_dmgs == ko_dmgs:
                score += 65
            en_costs = [tuple(a.get("cost") or []) for a in en_atks]
            ko_costs = [tuple(a.get("cost") or []) for a in ko_atks]
            if en_costs == ko_costs:
                score += 55
        else:
            score -= 20

        # Ability count match
        en_abs = en_card.get("abilities") or []
        ko_abs = ko_card.get("abilities") or []
        if len(en_abs) == len(ko_abs):
            score += 20

        # Rarity tier match (so regular RR matches RR and SAR matches SAR!)
        if rarity_tier(en_card.get("rarity", "")) == ko_rarity_tier(ko_card.get("pnum", "")):
            score += 18
    else:
        # Trainer or Energy: MUST match exact normalized Korean name (zero false matches!)
        if not (n_en and n_en == n_ko):
            return -1000
        info = ko_card.get("info", "")
        sub = en_card.get("subtype", "")
        if en_cat == "energy":
            if sub == "basic" and "기본" in ko_card["name"] and "에너지" in ko_card["name"]:
                score += 80
            elif sub == "special" and ("특수 에너지" in info or "에너지" in ko_card["name"]):
                score += 50
            else:
                return -500
        else:
            # Trainer subtype match
            if sub == "supporter" and "서포트" in info:
                score += 40
            elif sub == "item" and "아이템" in info:
                score += 40
            elif sub == "tool" and "도구" in info:
                score += 40
            elif sub == "stadium" and "스타디움" in info:
                score += 40
            elif info:
                score -= 25

        if rarity_tier(en_card.get("rarity", "")) == ko_rarity_tier(ko_card.get("pnum", "")):
            score += 15

    return score


def main() -> None:
    ko_raw: Dict[str, dict] = json.loads(KO_FILE.read_text("utf-8"))
    hij: Dict[str, dict] = json.loads(HIJ_FILE.read_text("utf-8"))

    # Filter ko cards to H, I, J, or Basic Energy (and keep all for fallback)
    ko_pkm_by_hp_type: Dict[Tuple[int, str], List[dict]] = {}
    ko_nonpkm: List[dict] = []
    ko_by_norm_name: Dict[str, List[dict]] = {}

    for v in ko_raw.values():
        if not v.get("image_ko"):
            continue
        nn = norm_name(v.get("name", ""))
        if nn:
            ko_by_norm_name.setdefault(nn, []).append(v)
        if v.get("hp") is not None:
            ko_pkm_by_hp_type.setdefault((v["hp"], v.get("type") or ""), []).append(v)
        else:
            ko_nonpkm.append(v)

    matched_total = 0
    matched_pkm = 0
    matched_trn = 0
    matched_eng = 0
    unmatched_samples = []

    for cid, card in hij.items():
        # Preserve English image URLs explicitly
        if "image_en" not in card:
            card["image_en"] = card.get("image", "")
            card["image_en_large"] = card.get("image_large", "") or card.get("image", "")

        # Override trainer/energy lookup name with official Pokémon Korea name when known
        if card["category"] != "pokemon" and card.get("en_name") in EN_TRAINER_TO_OFFICIAL_KO:
            card["name"] = EN_TRAINER_TO_OFFICIAL_KO[card["en_name"]]

        candidates: List[dict] = []
        nn = norm_name(card.get("name", ""))
        if card["category"] == "pokemon":
            candidates = list(ko_pkm_by_hp_type.get((card.get("hp"), card.get("type") or ""), []))
            if nn in ko_by_norm_name:
                seen_cn = {c["card_num"] for c in candidates}
                for x in ko_by_norm_name[nn]:
                    if x["card_num"] not in seen_cn:
                        candidates.append(x)
        else:
            candidates = ko_by_norm_name.get(nn, [])

        best_ko = None
        best_sc = 0
        min_threshold = 120 if card["category"] == "pokemon" else 110
        for kc in candidates:
            sc = score_match(card, kc)
            if sc > best_sc:
                best_sc = sc
                best_ko = kc

        if best_ko and best_sc >= min_threshold:
            matched_total += 1
            if card["category"] == "pokemon":
                matched_pkm += 1
            elif card["category"] == "trainer":
                matched_trn += 1
            else:
                matched_eng += 1

            card["image_ko"] = best_ko["image_ko"]
            card["image_ko_large"] = best_ko["image_ko_large"]
            card["ko_card_num"] = best_ko["card_num"]

            # Update to official Korean edition card name, abilities, attacks & text!
            if best_ko.get("name"):
                card["name"] = best_ko["name"]

            if card["category"] == "pokemon":
                ko_abs = best_ko.get("abilities") or []
                en_abs = card.get("abilities") or []
                if len(ko_abs) == len(en_abs):
                    for ea, ka in zip(en_abs, ko_abs):
                        if ka.get("name"):
                            ea["name"] = ka["name"]
                        if ka.get("text"):
                            ea["text"] = ka["text"]
                    if en_abs:
                        card["ability"] = en_abs[0]

                ko_atks = best_ko.get("attacks") or []
                en_atks = card.get("attacks") or []
                if len(ko_atks) == len(en_atks):
                    for ea, ka in zip(en_atks, ko_atks):
                        if ka.get("name"):
                            ea["name"] = ka["name"]
                        if ka.get("text"):
                            ea["text"] = ka["text"]
            else:
                if best_ko.get("text"):
                    card["text"] = best_ko["text"]
        else:
            # Fallback to English image if Korean print hasn't released yet
            card.setdefault("image_ko", card["image_en"])
            card.setdefault("image_ko_large", card["image_en_large"])
            unmatched_samples.append((cid, card["name"], card["en_name"], card["set_id"], card["category"]))

    HIJ_FILE.write_text(json.dumps(hij, ensure_ascii=False), "utf-8")
    print(f"Matched {matched_total}/{len(hij)} cards ({matched_total*100/len(hij):.1f}%) -> pkm:{matched_pkm}, trn:{matched_trn}, eng:{matched_eng}")
    print(f"Unmatched count: {len(unmatched_samples)} | sample: {unmatched_samples[:20]}")


if __name__ == "__main__":
    main()
