#!/usr/bin/env python3
"""
Repairs corrupted Korean card mappings in data/hij_cards.json where fuzzy matching
assigned another card's ko_card_num, name, text, attacks, and image_ko to the wrong card
(e.g. Perfect Order #86 Growing Grass Energy & #88 Telepathic Psychic Energy being
overwritten by #87 Rocky Fighting Energy).
"""

import ast
import json
import sys
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = BASE_DIR / "data" / "hij_cards.json"
SCRIPTS_DIR = BASE_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import localize_hij_ko as lko


def extract_dict_from_py(path: Path, var_name: str) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == var_name:
            return ast.literal_eval(node.value)
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == var_name:
                    return ast.literal_eval(node.value)
    return {}


def build_official_ko_map() -> dict:
    m = extract_dict_from_py(SCRIPTS_DIR / "build_hij_database.py", "TRAINER_AND_ENERGY_KO")
    m.update(extract_dict_from_py(SCRIPTS_DIR / "merge_official_korean_db.py", "EN_TRAINER_TO_OFFICIAL_KO"))
    m.update({
        # Trainers & Special Energies
        "Growing Grass Energy": "그로우 풀 에너지",
        "Rocky Fighting Energy": "록 격투 에너지",
        "Telepathic Psychic Energy": "텔레파시 초 에너지",
        "Nitro Fire Energy": "니트로 불꽃 에너지",
        "Bubbly Water Energy": "버블 물 에너지",
        "Magnetic Metal Energy": "마그넷 강철 에너지",
        "Shadowy Darkness Energy": "섀도 악 에너지",
        "Voltaic Lightning Energy": "볼트 번개 에너지",
        "Dangerous Laser": "데인저러스 광선",
        "Max Rod": "맥스 낚싯대",
        "Poké Vital A": "포켓바이탈 A",
        "Roto-Stick": "로토무 스틱",
        "Treasure Tracker": "트레저 트래커",
        "Brilliant Blender": "퍼펙트 믹서",
        "Call Bell": "콜벨",
        "Chill Teaser Toy": "장난감 캐처",
        "Dragon Elixir": "드래곤 엘릭서",
        "Enriching Energy": "리치 에너지",
        "Meddling Memo": "참견쟁이 메모",
        "Neutralization Zone": "뉴트럴 센터",
        "Binding Mochi": "사슬 떡",
        "Lucky Helmet": "행운의 헬멧",
        "Blowtorch": "히트 버너",
        "Energy Switch": "에너지 스위치",
        "Energy Search": "에너지 전송",
        "Energy Swatter": "에너지 해머",
        "TM Machine": "기술머신 머신",
        "Redeemable Ticket": "교환권",
        "Team Rocket's Great Ball": "로켓단의 슈퍼볼",
        "Team Rocket's Transceiver": "로켓단의 리시버",
        "Team Rocket's Bother-Bot": "로켓단의 방해로봇",
        "Team Rocket's Venture Bomb": "로켓단의 폭탄",
        "Team Rocket's Energy": "로켓단의 에너지",
        "Team Rocket's Archer": "로켓단의 아폴로",
        "Anthea & Concordia": "사랑의 여신과 평화의 여신",
        "Roxie's Performance": "보미카의 라이브",
        "AZ's Tranquility": "AZ의 평온",
        "Brock's Scouting": "웅의 스카우트",
        "Ruffian": "불량배",
        "Black Belt's Training": "태권왕의 수련",
        "Janine's Secret Art": "도희의 비술",
        "Larry's Skill": "청목의 기량",
        "Picnicker": "피크닉걸",
        "Lana's Aid": "수련의 보살핌",
        "Cook": "요리사",
        "Caretaker": "관리인",
        "Perrin": "세류",
        "Kieran": "카지",
        "Xerosic's Machinations": "크세로시키의 계략",
        "Colress's Tenacity": "아크로마의 집념",
        "Levincia": "누룩스시티",
        "Nighttime Mine": "밤의 광산",
        "Granite Cave": "바위 동굴",
        "Spikemuth Gym": "스파이크마을 체육관",
        "Paradise Resort": "파라다이스 리조트",
        "Tremendous Bomb": "대폭발 폭탄",
        "Backtrack Badge": "리트라이 배지",
        "Great Haul Net": "대어 뜰채",
        "Transformation Tome": "변신 서적",
        "Adventure Lantern": "모험의 랜턴",
        "Custom Vest": "특별주문조끼",
        "Ange Floette": "앙주 플라엣테",
        "Prism Tower": "프리즘타워",
        "Rust Syndicate Grunt": "녹슨단 조무래기",
        "Emcee's Hype": "MC의 열기",
        "Tate & Liza's Training": "풍&란의 수련",
        "Aarune": "성한",
        "Philippe": "지프",
        "Antique Plume Fossil": "오래된 날개화석",
        "Antique Cover Fossil": "오래된 덮개화석",
        "Antique Root Fossil": "오래된 뿌리화석",
        "Antique Armor Fossil": "오래된 방패화석",
        "Antique Skull Fossil": "오래된 두개화석",
        "Antique Jaw Fossil": "오래된 턱화석",
        "Antique Sail Fossil": "오래된 지느러미화석",
        "Technical Machine: Fluorite": "기술머신 플루오라이트",
        "Payapa Berry": "야파열매",
        "Babiri Berry": "바리비열매",
        "Colbur Berry": "마코열매",
        "Powerglass": "힘의 모래시계",
        "Survival Brace": "서바이브 깁스",
        "Iris's Fighting Spirit": "아이리스의 투지",
        # Pokémon names in collision groups
        "Amoonguss ex": "뽀록나 ex",
        "Blaziken ex": "번치코 ex",
        "Castform Sunny Form": "캐스퐁 태양의 모습",
        "Cherrim": "체리꼬",
        "Cherubi": "체리버",
        "Cinderace": "에이스번",
        "Cinderace ex": "에이스번 ex",
        "Delphox": "마폭시",
        "Drifblim": "둥실라이드",
        "Ethan's Pichu": "심향의 피츄",
        "Flamigo ex": "꼬이밍고 ex",
        "Giratina": "기라티나",
        "Houndstone ex": "묘두기 ex",
        "Hydreigon": "삼삼드래",
        "Iono's Electrode": "모야모의 붐볼",
        "Jirachi": "지라치",
        "Jolteon ex": "쥬피썬더 ex",
        "Kilowattrel ex": "찌리비크 ex",
        "Larry's Komala": "청목의 자말라",
        "Larry's Rufflet": "청목의 수리둥보",
        "Lickilicky": "내룸벨트",
        "Lillie's Comfey": "릴리에의 큐아링",
        "Lillie's Cutiefly": "릴리에의 에블리",
        "Lunala": "루나아라",
        "Luxray": "렌트라",
        "Marnie's Morpeko": "마리의 모르페코",
        "Marnie's Scraggy": "마리의 곤율랭",
        "Maschiff": "오라티프",
        "Mega Sharpedo ex": "메가샤크니아 ex",
        "Mega Skarmory ex": "메가무장조 ex",
        "Mew ex": "뮤 ex",
        "Minior": "메테노",
        "N's Joltik": "N의 파쪼옥",
        "Nidoran ♀": "니드런♀",
        "Nidoran♀": "니드런♀",
        "Ninjask": "아이스크",
        "Noivern": "음번",
        "Purugly": "몬냥이",
        "Rayquaza": "레쿠쟈",
        "Shedinja": "껍질몬",
        "Shuckle": "단단지",
        "Smeargle": "루브도",
        "Smoochum": "뽀뽀라",
        "Swellow": "스왈로",
        "Tapu Koko ex": "카푸꼬꼬꼭 ex",
        "Team Rocket's Chingling": "로켓단의 랑딸랑",
        "Team Rocket's Mimikyu": "로켓단의 따라큐",
        "Team Rocket's Nidoking ex": "로켓단의 니드킹 ex",
        "Tranquill": "유토브",
        "Tynamo": "저리어",
        "Unfezant": "켄호로우",
        "Vespiquen": "비퀸",
        "Wooper": "우파",
        "Zangoose ex": "쟝고 ex",
        "Zoroark ex": "조로아크 ex",
        "Shaymin": "쉐이미",
        "Yveltal": "이벨타르",
        "Sneasel": "포푸니",
        "Toxel": "일레즌",
        "Toxtricity": "스트린더",
        "Medicham": "요가램",
        "Murkrow": "니로우",
        "Pawmi": "빠모",
        "Lokix": "엑스레그",
        "Pachirisu": "파치리스",
        "Ninetales": "나인테일",
        "Fletchinder": "불화살빈",
        "Talonflame": "파이어로",
        "Flittle": "하느라기",
        "Rapidash": "날쌩마",
        "Budew": "꼬몽울",
        "Zeraora": "제라오라",
        "Dunsparce": "노고치",
        "Larry's Dunsparce": "청목의 노고치",
        "Patrat": "보르쥐",
        "Skitty": "에나비",
        "Ribombee": "에리본",
        "Lillie's Ribombee": "릴리에의 에리본",
        "Jolteon": "쥬피썬더",
        "Ledian": "레디안",
        "Talonflame ex": "파이어로 ex",
        "Quagsire": "누오",
    })
    return m


def norm_ko(s: str) -> str:
    return (s or "").replace(" ", "").lower()


def relocalize_card_texts(c: dict) -> None:
    if c.get("en_text"):
        c["text"] = lko.translate_rule_text_ko(c["en_text"])
    for ab in c.get("abilities") or []:
        if ab.get("en_name"):
            ab["name"] = lko.ABILITY_KO.get(ab["en_name"], ab["en_name"])
        if ab.get("en_text"):
            ab["text"] = lko.translate_rule_text_ko(ab["en_text"])
    for atk in c.get("attacks") or []:
        if atk.get("en_name"):
            atk["name"] = lko.ATTACK_KO.get(atk["en_name"], atk["en_name"])
        if atk.get("en_text"):
            atk["text"] = lko.translate_rule_text_ko(atk["en_text"])


def main():
    with open(DATA_FILE, encoding="utf-8") as f:
        cards = json.load(f)

    official_ko = build_official_ko_map()

    # Normalize Nidoran ♀ -> Nidoran♀ so 4-copy rule treats them identically
    for c in cards.values():
        if c.get("en_name") == "Nidoran ♀":
            c["en_name"] = "Nidoran♀"

    # 1. Identify all ko_card_num collisions
    ko_num_to_cards = defaultdict(list)
    for c in cards.values():
        kn = c.get("ko_card_num")
        if kn:
            ko_num_to_cards[kn].append(c)

    colliding_ids = set()
    for kn, lst in ko_num_to_cards.items():
        if len({c["en_name"] for c in lst}) > 1:
            for c in lst:
                colliding_ids.add(c["id"])

    # 2. Build clean en_name -> (ko_name, image_ko, image_ko_large) from non-colliding cards
    clean_en_to_ko = {}
    clean_en_to_img = {}
    for c in cards.values():
        if c["id"] not in colliding_ids:
            en = c["en_name"]
            if en not in clean_en_to_ko:
                clean_en_to_ko[en] = c["name"]
            if "pokemoncard.co.kr" in (c.get("image_ko") or "") and en not in clean_en_to_img:
                clean_en_to_img[en] = (c["image_ko"], c.get("image_ko_large") or c["image_ko"])

    # Also check colliding cards that ARE the true owner of their ko_card_num
    for cid in colliding_ids:
        c = cards[cid]
        en = c["en_name"]
        expected = official_ko.get(en) or clean_en_to_ko.get(en)
        if expected and norm_ko(expected) == norm_ko(c["name"]):
            if "pokemoncard.co.kr" in (c.get("image_ko") or "") and en not in clean_en_to_img:
                clean_en_to_img[en] = (c["image_ko"], c.get("image_ko_large") or c["image_ko"])

    # 3. Repair every card whose name mismatches its authoritative Korean name
    repaired_cards = 0
    repaired_images_to_en = 0
    repaired_images_from_clean = 0

    for c in cards.values():
        en = c["en_name"]
        expected = official_ko.get(en) or clean_en_to_ko.get(en)
        if not expected:
            continue

        is_wrong_name = norm_ko(c["name"]) != norm_ko(expected)
        if is_wrong_name:
            repaired_cards += 1
            c["name"] = expected
            c.pop("ko_card_num", None)
            relocalize_card_texts(c)
            if en in clean_en_to_img:
                c["image_ko"], c["image_ko_large"] = clean_en_to_img[en]
                repaired_images_from_clean += 1
            else:
                # Never show another card's Korean image! Use this card's exact official scan.
                c["image_ko"] = c.get("image_en") or c.get("image") or ""
                c["image_ko_large"] = c.get("image_en_large") or c.get("image_large") or c["image_ko"]
                repaired_images_to_en += 1

    # 4. Recompute deterministic func_group so identical-effect/stat alternate arts always share one func_group
    for c in cards.values():
        if c["category"] == "pokemon":
            atks_sig = "|".join(
                f"{a.get('en_name','')}:{a.get('damage_raw') or a.get('damage', 0)}"
                for a in (c.get("attacks") or [])
            )
            abs_sig = "|".join(ab.get("en_name", "") for ab in (c.get("abilities") or []))
            c["func_group"] = f"PKM|{c['en_name']}|{c.get('hp',0)}|{c.get('type','')}|{abs_sig}|{atks_sig}"
        elif c["category"] == "trainer":
            c["func_group"] = f"TRN|{c.get('subtype','')}|{c['en_name']}"
        else:
            c["func_group"] = f"ENG|{c.get('subtype','')}|{c['en_name']}"

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(cards, f, ensure_ascii=False)

    # Verify remaining collisions
    ko_to_ens = defaultdict(set)
    en_to_kos = defaultdict(set)
    for c in cards.values():
        ko_to_ens[c["name"]].add(c["en_name"])
        en_to_kos[c["en_name"]].add(c["name"])
    rem_ko = [(k, sorted(v)) for k, v in ko_to_ens.items() if len(v) > 1]
    rem_en = [(k, sorted(v)) for k, v in en_to_kos.items() if len(v) > 1]

    print(f"Repaired {repaired_cards} corrupted cards! (clean_ko_img={repaired_images_from_clean}, exact_en_img={repaired_images_to_en})")
    print(f"Remaining ko_name->multi en_name: {len(rem_ko)} {rem_ko[:10]}")
    print(f"Remaining en_name->multi ko_name: {len(rem_en)} {rem_en[:10]}")
    for cid in ("me3-86", "me3-87", "me3-88"):
        c = cards[cid]
        print(f"  Verify {cid}: name={c['name']} | en_name={c['en_name']} | img_ko={c['image_ko'][-42:]}")


if __name__ == "__main__":
    main()
