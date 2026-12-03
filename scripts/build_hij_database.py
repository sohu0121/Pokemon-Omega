#!/usr/bin/env python3
"""
Compiles all 3,219 H, I, and J Regulation Mark cards + 8 Basic Energy cards
from cached PokemonTCG/pokemon-tcg-data JSONs + PokeAPI Korean localization CSVs
into data/hij_cards.json for Pokémon TCG Arena.
"""

import csv
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

CACHE_DIR = Path("/Users/kyuhyeon/.gemini/antigravity/brain/7e7fcc6d-cfd5-4948-8918-227196037207/scratch/hij_raw_cache")
PROJECT_DIR = Path("/Users/kyuhyeon/.gemini/antigravity/scratch/pokemon-tcg-online")
DATA_DIR = PROJECT_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

ARTWORK_BASE = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/other/official-artwork"

# Official Korean translations for Trainer Owners, Forms, and H/I/J Trainers & Energies
OWNER_KO = {
    "N": "N의",
    "Lillie": "릴리에의",
    "Hop": "호브의",
    "Iono": "모야모의",
    "Marnie": "마리의",
    "Steven": "성호의",
    "Cynthia": "난천의",
    "Ethan": "심향의",
    "Misty": "이슬의",
    "Erika": "민화의",
    "Larry": "청목의",
    "Arven": "페퍼의",
    "Team Rocket": "로켓단의",
}

PREFIX_KO = [
    ("Teal Mask ", "벽록의 가면 "),
    ("Wellspring Mask ", "우물의 가면 "),
    ("Hearthflame Mask ", "화로의 가면 "),
    ("Cornerstone Mask ", "주춧돌의 가면 "),
    ("Bloodmoon ", "붉은달 "),
    ("Alolan ", "알로라 "),
    ("Galarian ", "가라르 "),
    ("Hisuian ", "히스이 "),
    ("Paldean ", "팔데아 "),
    ("Origin Forme ", "오리진폼 "),
    ("Therian Forme ", "영물폼 "),
    ("Incarnate Forme ", "화신폼 "),
    ("Black ", "블랙 "),
    ("White ", "화이트 "),
    ("Shining ", "빛나는 "),
    ("Radiant ", "찬란한 "),
    ("Fan ", "스핀"),
    ("Heat ", "히트"),
    ("Wash ", "워시"),
    ("Frost ", "프로스트"),
    ("Mow ", "커트"),
]

TRAINER_AND_ENERGY_KO: Dict[str, str] = {
    # Basic Energies
    "Basic Grass Energy": "기본 풀 에너지",
    "Basic Fire Energy": "기본 불꽃 에너지",
    "Basic Water Energy": "기본 물 에너지",
    "Basic Lightning Energy": "기본 번개 에너지",
    "Basic Psychic Energy": "기본 초 에너지",
    "Basic Fighting Energy": "기본 격투 에너지",
    "Basic Darkness Energy": "기본 악 에너지",
    "Basic Metal Energy": "기본 강철 에너지",

    # Special Energies (H / I / J)
    "Luminous Energy": "루미너스 에너지",
    "Jet Energy": "제트 에너지",
    "Mist Energy": "미스트 에너지",
    "Legacy Energy": "레거시 에너지",
    "Neo Upper Energy": "네오어퍼 에너지",
    "Enriching Energy": "풍요 에너지",
    "Boomerang Energy": "부메랑 에너지",
    "Prism Energy": "프리즘 에너지",
    "Spiky Energy": "스파이키 에너지",
    "Ignition Energy": "이그니션 에너지",
    "Team Rocket's Energy": "로켓단의 에너지",
    "Growing Grass Energy": "그로잉 풀 에너지",
    "Nitro Fire Energy": "니트로 불꽃 에너지",
    "Bubbly Water Energy": "버블리 물 에너지",
    "Voltaic Lightning Energy": "볼트 번개 에너지",
    "Telepathic Psychic Energy": "텔레패시 초 에너지",
    "Rocky Fighting Energy": "록키 격투 에너지",
    "Shadowy Darkness Energy": "섀도우 악 에너지",
    "Magnetic Metal Energy": "마그네틱 강철 에너지",

    # Staples — Items & ACE SPECs
    "Buddy-Buddy Poffin": "친친포핀",
    "Ultra Ball": "하이퍼볼",
    "Poké Ball": "몬스터볼",
    "Great Ball": "수퍼볼",
    "Master Ball": "마스터볼",
    "Love Ball": "러브볼",
    "Dusk Ball": "다크볼",
    "Team Rocket's Great Ball": "로켓단의 수퍼볼",
    "Rare Candy": "이상한사탕",
    "Night Stretcher": "밤의 들것",
    "Switch": "포켓몬 교체",
    "Prime Catcher": "프라임캐처",
    "Pokémon Catcher": "포켓몬 캐처",
    "Unfair Stamp": "언페어스탬프",
    "Secret Box": "시크릿박스",
    "Precious Trolley": "프레셔스트롤리",
    "Hyper Aroma": "하이퍼아로마",
    "Max Rod": "맥스로드",
    "Scoop Up Cyclone": "회수사이클론",
    "Scramble Switch": "스크램블스위치",
    "Megaton Blower": "메가톤블로어",
    "Miracle Headset": "미라클헤드셋",
    "Awakening Drum": "각성의 북",
    "Reboot Pod": "리부트포드",
    "Brilliant Blender": "브릴리언트블렌더",
    "Treasure Tracker": "트레저트래커",
    "Dangerous Laser": "데인저러스레이저",
    "Poké Vital A": "포켓바이탈 A",
    "Energy Search Pro": "에너지탐색 프로",
    "Energy Search": "에너지 탐색",
    "Energy Retrieval": "에너지 회수",
    "Energy Recycler": "에너지 리사이클러",
    "Energy Switch": "에너지 교체",
    "Glass Trumpet": "유리나팔",
    "Bug Catching Set": "벌레잡기세트",
    "Tera Orb": "테라오브",
    "Pokégear 3.0": "포켓기어 3.0",
    "Poké Pad": "포켓패드",
    "Crushing Hammer": "크래시해머",
    "Tool Scrapper": "툴스크래퍼",
    "Sacred Ash": "성스러운분말",
    "Potion": "상처약",
    "Super Potion": "좋은상처약",
    "Accompanying Flute": "동행의 피리",
    "Redeemable Ticket": "교환티켓",
    "Hand Trimmer": "핸드트리머",
    "Wondrous Patch": "원더패치",
    "Mega Signal": "메가시그널",
    "TM Machine": "기술머신 장치",
    "Premium Power Pro": "프리미엄파워프로",
    "Repel": "실버스프레이",
    "N's PP Up": "N의 포인트업",
    "Hop's Bag": "호브의 가방",
    "Team Rocket's Transceiver": "로켓단의 트랜시버",
    "Team Rocket's Venture Bomb": "로켓단의 깜짝폭탄",
    "Blowtorch": "블로토치",
    "Antique Cover Fossil": "고대의 덮개화석",
    "Antique Plume Fossil": "고대의 날개화석",
    "Antique Root Fossil": "고대의 뿌리화석",
    "Antique Armor Fossil": "고대의 방패화석",
    "Antique Jaw Fossil": "고대의 턱화석",
    "Antique Sail Fossil": "고대의 지느러미화석",
    "Antique Skull Fossil": "고대의 두개골화석",

    # Pokémon Tools
    "Sparkling Crystal": "반짝이는 결정",
    "Maximum Belt": "맥시멈벨트",
    "Hero's Cape": "히어로망토",
    "Survival Brace": "서바이벌깁스",
    "Deluxe Bomb": "디럭스봄",
    "Amulet of Hope": "희망의 부적",
    "Rescue Board": "긴급보드",
    "Air Balloon": "풍선",
    "Ancient Booster Energy Capsule": "고대의 부스트 에너지 캡슐",
    "Future Booster Energy Capsule": "미래의 부스트 에너지 캡슐",
    "Counter Gain": "카운터게인",
    "Lucky Helmet": "행운의 헬멧",
    "Heavy Baton": "헤비배턴",
    "Powerglass": "힘의 모래시계",
    "Binding Mochi": "사슬모찌",
    "Brave Bangle": "용맹의 뱅글",
    "Gravity Gemstone": "중력의 원석",
    "Handheld Fan": "핸디서큘레이터",
    "Punk Helmet": "펑크헬멧",
    "Sacred Charm": "성스러운 부적",
    "Lillie's Pearl": "릴리에의 진주",
    "Hop's Choice Band": "호브의 구애머리띠",
    "Cynthia's Power Weight": "난천의 파워웨이트",
    "Light Ball": "전기구슬",
    "Technical Machine: Fluorite": "기술머신 플로라이트",

    # Stadiums
    "Area Zero Underdepths": "제로의 대공동",
    "Jamming Tower": "재밍타워",
    "Gravity Mountain": "그라비티마운틴",
    "Grand Tree": "위대한 대수",
    "Neutralization Zone": "뉴트럴존",
    "Academy at Night": "밤의 아카데미",
    "Festival Grounds": "축제의 광장",
    "Perilous Jungle": "위험한 밀림",
    "Full Metal Lab": "풀메탈실험실",
    "Levincia": "볼 진",
    "N's Castle": "N의 성",
    "Postwick": "펄롱마을",
    "Spikemuth Gym": "털마을 체육관",
    "Battle Cage": "배틀케이지",
    "Lively Stadium": "활기찬 스타디움",
    "Team Rocket's Watchtower": "로켓단의 감시탑",
    "Team Rocket's Factory": "로켓단의 팩토리",
    "Lumiose City": "미르시티",
    "Prism Tower": "프리즘타워",
    "Mystery Garden": "신비의 정원",
    "Forest of Vitality": "활력의 숲",
    "Surfing Beach": "서핑비치",

    # Supporters
    "Boss's Orders": "보스의 지령",
    "Lillie's Determination": "릴리에의 결심",
    "Carmine": "시유",
    "Crispin": "아카마",
    "Briar": "브라이어",
    "Kieran": "카지",
    "Judge": "저지맨",
    "Cheren": "체렌",
    "Pokémon Center Lady": "포켓몬센터 직원",
    "Ciphermaniac's Codebreaking": "암호마니아의 해독",
    "Explorer's Guidance": "탐험가의 선도",
    "Morty's Conviction": "유빈의 확신",
    "Bianca's Devotion": "벨의 진심",
    "Eri": "추명",
    "Lana's Aid": "수련의 보살핌",
    "Perrin": "세류",
    "Hassel": "팔자크",
    "Caretaker": "관리인",
    "Colress's Tenacity": "아크로마의 집념",
    "Janine's Secret Art": "도희의 비술",
    "Cassiopeia": "카시오페아",
    "Xerosic's Machinations": "크세로시키의 계략",
    "Lacey": "타로",
    "Kofu": "공푸",
    "Cyrano": "시라노",
    "Drayton": "제빈",
    "Lisia's Appeal": "루티아의 어필",
    "Jasmine's Gaze": "규리의 시선",
    "Clemont's Quick Wit": "시트론의 기지",
    "Surfer": "서퍼",
    "Amarys": " 네리네",
    "Black Belt's Training": "태권도왕의 수련",
    "Brock's Scouting": "웅이의 스카우트",
    "Iris's Fighting Spirit": "아이리스의 투지",
    "N's Plan": "N의 계획",
    "Ethan's Adventure": "심향의 모험",
    "Misty's Vitality": "이슬의 활력",
    "Team Rocket's Giovanni": "로켓단의 비주기",
    "Team Rocket's Archer": "로켓단의 아폴로",
    "Team Rocket's Ariana": "로켓단의 아테나",
    "Team Rocket's Petrel": "로켓단의 람다",
    "Team Rocket's Proton": "로켓단의 랜스",
    "Hilda": "투희",
    "Rosa's Encouragement": "명희의 격려",
    "Fennel": "주리",
    "Anthea & Concordia": "사랑과 평화의 여신",
    "Dawn": "빛나",
    "Wally's Compassion": "민진의 배려",
    "Acerola's Mischief": "아세로라의 장난",
    "Lt. Surge's Bargain": "마티스의 거래",
    "Zinnia's Trust": "피아나의 신뢰",
    "AZ's Tranquility": "AZ의 평온",
    "Aarune": "길리",
    "Adventure Lantern": "모험의 랜턴",
    "Adversity Policy": "역경보험",
    "Ange Floette": "앙주 플라엣테",
    "Arven's Sandwich": "페퍼의 샌드위치",
    "Babiri Berry": "리리열매",
    "Backtrack Badge": "귀환 배지",
    "Billy & O'Nare": "빌리와 오네어",
    "Boxed Order": "오더박스",
    "Call Bell": "콜벨",
    "Canari": "카나리",
    "Chill Teaser Toy": "깜짝장난감",
    "Colbur Berry": "마자열매",
    "Community Center": "커뮤니티센터",
    "Cook": "요리사",
    "Core Memory": "코어메모리",
    "Custom Vest": "커스텀조끼",
    "Dark Bell": "다크벨",
    "Deduction Kit": "추리키트",
    "Dizzying Valley": "어지럼계곡",
    "Dragon Elixir": "드래곤엘릭서",
    "Drasna": "드세나",
    "Emcee's Hype": "MC의 열기",
    "Emma": "마티에르",
    "Energy Coin": "에너지코인",
    "Energy Swatter": "에너지채",
    "Enhanced Hammer": "개조해머",
    "Fighting Gong": "격투의 징",
    "Firebreather": "불뿜기꾼",
    "Fossil Quarry": "화석채굴장",
    "Friends in Paldea": "팔데아의 동료들",
    "Gladion's Final Battle": "글라디오의 결전",
    "Granite Cave": "바위동굴",
    "Great Haul Net": "만선의 그물",
    "Grimsley's Move": "블래리의 승부수",
    "Grisham": "그리",
    "Gwynn": "무쿠",
    "Haban Berry": "하반열매",
    "Harlequin": "어릿광대",
    "Hole-Digging Shovel": "구멍파기삽",
    "Iron Defender": "아이언디펜더",
    "Jacinthe": "유카리",
    "Jett": "제트",
    "Jumbo Ice Cream": "점보아이스크림",
    "Larry's Skill": "청목의 실력",
    "Legendary Pyroduct": "전설의 화로",
    "Legendary Summit": "전설의 산봉우리",
    "Legendary Trench": "전설의 해구",
    "Lucian": "오엽",
    "Lumiose Galette": "미르갈레트",
    "Meddling Memo": "참견메모",
    "Mega Rayquaza Cap": "메가레쿠쟈 캡",
    "Naveen": "루디",
    "Nighttime Mine": "심야의 광산",
    "Occa Berry": "오카열매",
    "Ogre's Mask": "도깨비의 가면",
    "Paradise Resort": "파라다이스리조트",
    "Passho Berry": "꼬시개열매",
    "Payapa Berry": "페이야열매",
    "Philippe": "필립",
    "Picnicker": "피크닉걸",
    "Raifort": "레포르",
    "Risky Ruins": "위험한 유적",
    "Roto-Stick": "로토스틱",
    "Roxie's Performance": "보미카의 라이브",
    "Ruffian": "불량배",
    "Rust Syndicate Grunt": "녹슨조 조원",
    "Salvatore": "세이지",
    "Special Red Card": "스페셜레드카드",
    "Strange Timepiece": "기묘한 회중시계",
    "Tarragon": "타라곤",
    "Tasty Rice Ball": "맛있는 주먹밥",
    "Tate & Liza's Training": "풍과 란의 특훈",
    "Team Rocket's Bother-Bot": "로켓단의 방해봇",
    "Team Rocket's Hypnotizer": "로켓단의 최면장치",
    "Thick Scale": "두꺼운 비늘",
    "Transformation Tome": "변신의 비전서",
    "Tremendous Bomb": "거대폭탄",
    "Tyme": "타임",
    "Urbain": "가이",
    "Waitress": "웨이트리스",
}

TYPE_KO = {
    "Grass": "풀",
    "Fire": "불꽃",
    "Water": "물",
    "Lightning": "번개",
    "Psychic": "초",
    "Fighting": "격투",
    "Darkness": "악",
    "Metal": "강철",
    "Dragon": "드래곤",
    "Colorless": "무색",
}


def load_pokeapi_maps() -> Tuple[Dict[int, str], Dict[str, str], Dict[str, str]]:
    """Returns (dex_id -> ko_species, lower_en_species -> ko_species, lower_en_move -> ko_move)."""
    dex_to_ko: Dict[int, str] = {}
    en_to_dex: Dict[str, int] = {}
    sp_file = CACHE_DIR / "pokemon_species_names.csv"
    if sp_file.exists():
        with sp_file.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                sid = int(row["pokemon_species_id"])
                lang = int(row["local_language_id"])
                if lang == 3:  # Korean
                    dex_to_ko[sid] = row["name"]
                elif lang == 9:  # English
                    en_to_dex[row["name"].lower()] = sid

    en_sp_to_ko = {en: dex_to_ko[did] for en, did in en_to_dex.items() if did in dex_to_ko}

    en_move_to_ko: Dict[str, str] = {}
    mv_file = CACHE_DIR / "move_names.csv"
    if mv_file.exists():
        mv_ko: Dict[int, str] = {}
        mv_en: Dict[int, str] = {}
        with mv_file.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                mid = int(row["move_id"])
                lang = int(row["local_language_id"])
                if lang == 3:
                    mv_ko[mid] = row["name"]
                elif lang == 9:
                    mv_en[mid] = row["name"].lower()
        for mid, ename in mv_en.items():
            if mid in mv_ko:
                en_move_to_ko[ename] = mv_ko[mid]

    return dex_to_ko, en_sp_to_ko, en_move_to_ko


def translate_pokemon_name(en_name: str, dex_nums: List[int], dex_to_ko: Dict[int, str], en_sp_to_ko: Dict[str, str]) -> str:
    working = en_name.strip()
    owner_prefix = ""
    m_own = re.match(r"^([A-Za-z ]+?)['’]s\s+(.+)$", working)
    if m_own:
        raw_owner, rest = m_own.group(1), m_own.group(2)
        owner_prefix = OWNER_KO.get(raw_owner, f"{raw_owner}의") + " "
        working = rest

    is_mega = False
    if working.startswith("Mega "):
        is_mega = True
        working = working[5:]

    is_ex = False
    if working.endswith(" ex"):
        is_ex = True
        working = working[:-3]

    mega_suffix = ""
    if is_mega and (working.endswith(" X") or working.endswith(" Y")):
        mega_suffix = working[-2:]
        working = working[:-2]

    form_prefix = ""
    for p_en, p_ko in PREFIX_KO:
        if working.startswith(p_en):
            form_prefix = p_ko
            working = working[len(p_en):]
            break

    # Resolve base species Korean name
    ko_base = None
    if dex_nums and dex_nums[0] in dex_to_ko:
        ko_base = dex_to_ko[dex_nums[0]]
    if not ko_base:
        ko_base = en_sp_to_ko.get(working.lower())

    if not ko_base:
        # Paradox Pokémon & multi-word species fallback via en_sp_to_ko
        ko_base = working

    mega_str = "메가" if is_mega else ""
    ex_str = " ex" if is_ex else ""
    return f"{owner_prefix}{form_prefix}{mega_str}{ko_base}{mega_suffix}{ex_str}".strip()


def translate_rule_text_ko(en_text: str) -> str:
    """Translates standard English Pokémon TCG effect phrasing into readable Korean TCG phrasing."""
    if not en_text:
        return ""
    t = " ".join(en_text.split())

    replacements = [
        ("As long as this Pokémon is on your Bench, prevent all damage done to this Pokémon by attacks (both yours and your opponent's).",
         "[테라스탈] 이 포켓몬은 벤치에 있는 한, 기술의 데미지를 받지 않는다."),
        ("When your Pokémon ex is Knocked Out, your opponent takes 2 Prize cards.",
         "[포켓몬 ex 룰] 포켓몬 ex가 기절한 경우 상대는 프라이즈를 2장 가져간다."),
        ("When your Mega Evolution Pokémon ex is Knocked Out, your opponent takes 3 Prize cards.",
         "[메가진화 ex 룰] 메가진화 포켓몬 ex가 기절한 경우 상대는 프라이즈를 3장 가져간다."),
        ("You can't have more than 1 ACE SPEC card in your deck.",
         "[ACE SPEC] 덱에 ACE SPEC 카드는 총 1장만 넣을 수 있다."),
        ("You may play any number of Item cards during your turn.", ""),
        ("You may play only 1 Supporter card during your turn.", ""),
        ("You may attach any number of Pokémon Tool cards to your Pokémon during your turn. You may attach only 1 Pokémon Tool to each Pokémon, and it stays attached.", ""),
        ("You may play only 1 Stadium card during your turn. Put it next to the Active Spot, and discard it if another Stadium comes into play. A Stadium with the same name can't be played.", ""),
        ("Once during your turn, you may", "자신의 차례에 1번 사용할 수 있다:"),
        ("Once during each player's turn, that player may", "양 플레이어는 자신의 차례마다 1번 사용할 수 있다:"),
        ("Discard your hand and draw 7 cards.", "자신의 패를 모두 트래쉬하고 덱에서 7장 뽑는다."),
        ("Shuffle your hand into your deck. Then, draw", "자신의 패를 모두 덱으로 되돌리고 섞은 뒤, 카드를 뽑는다:"),
        ("Switch in 1 of your opponent's Benched Pokémon to the Active Spot.", "상대의 벤치 포켓몬을 1마리 선택해 배틀 포켓몬과 교체한다."),
        ("Switch your Active Pokémon with 1 of your Benched Pokémon.", "자신의 배틀 포켓몬을 벤치 포켓몬과 교체한다."),
        ("Switch this Pokémon with 1 of your Benched Pokémon.", "이 포켓몬을 벤치 포켓몬과 교체한다."),
        ("Then, shuffle your deck.", "그리고 덱을 섞는다."),
        ("Flip a coin. If heads,", "동전을 1번 던져 앞면이 나오면,"),
        ("Flip a coin. If tails, this attack does nothing.", "동전을 1번 던져 뒷면이 나오면 이 기술은 실패한다."),
        ("Your opponent's Active Pokémon is now Poisoned.", "상대의 배틀 포켓몬을 독으로 만든다."),
        ("Your opponent's Active Pokémon is now Burned.", "상대의 배틀 포켓몬을 화상으로 만든다."),
        ("Your opponent's Active Pokémon is now Asleep.", "상대의 배틀 포켓몬을 잠듦으로 만든다."),
        ("Your opponent's Active Pokémon is now Paralyzed.", "상대의 배틀 포켓몬을 마비로 만든다."),
        ("Your opponent's Active Pokémon is now Confused.", "상대의 배틀 포켓몬을 혼란으로 만든다."),
        ("During your next turn, this Pokémon can't attack.", "자신의 다음 차례에 이 포켓몬은 기술을 사용할 수 없다."),
        ("During your next turn, this Pokémon can't use", "자신의 다음 차례에 이 포켓몬은 같은 기술을 사용할 수 없다:"),
        ("This attack's damage isn't affected by Weakness or Resistance", "이 기술의 데미지는 약점·저항력을 계산하지 않는다"),
    ]
    for src, dst in replacements:
        t = t.replace(src, dst)

    # Regex translations for common clauses
    t = re.sub(r"Draw (\d+) cards?\.", r"덱에서 카드를 \1장 뽑는다.", t)
    t = re.sub(r"Heal (\d+) damage from this Pokémon\.", r"이 포켓몬의 HP를 \1 회복한다.", t)
    t = re.sub(r"Heal (\d+) damage from 1 of your Pokémon\.", r"자신의 포켓몬 1마리의 HP를 \1 회복한다.", t)
    t = re.sub(r"This Pokémon also does (\d+) damage to itself\.", r"이 포켓몬에게도 \1 데미지를 준다.", t)
    t = re.sub(r"Discard (\d+) Energy from this Pokémon\.", r"이 포켓몬에게 붙어 있는 에너지를 \1개 트래쉬한다.", t)
    t = re.sub(r"Discard all Energy from this Pokémon\.", r"이 포켓몬에게 붙어 있는 에너지를 모두 트래쉬한다.", t)
    t = re.sub(r"Search your deck for up to (\d+) Basic Pokémon with (\d+) HP or less and put them onto your Bench\.",
               r"덱에서 HP \2 이하인 기본 포켓몬을 최대 \1장까지 선택해 벤치로 내보낸다.", t)
    return t.strip()


def parse_damage_str(dmg_str: str) -> Tuple[int, str]:
    if not dmg_str:
        return 0, ""
    m = re.match(r"^(\d+)([+×x\-]?)$", dmg_str.strip())
    if not m:
        digits = re.findall(r"\d+", dmg_str)
        return (int(digits[0]) if digits else 0), ""
    mod = m.group(2)
    if mod == "x":
        mod = "×"
    return int(m.group(1)), mod


def main():
    dex_to_ko, en_sp_to_ko, en_move_to_ko = load_pokeapi_maps()
    sets_meta = {
        s["id"]: s["name"]
        for s in json.loads((CACHE_DIR / "sets_en.json").read_text("utf-8"))
    }

    compiled_cards: Dict[str, dict] = {}

    # 1. Add the 8 Official Scarlet & Violet Basic Energies (sve-1 .. sve-8)
    sve_file = CACHE_DIR / "set_sve.json"
    basic_energy_types_seen = set()
    if sve_file.exists():
        for c in json.loads(sve_file.read_text("utf-8")):
            name = c["name"]
            if not name.startswith("Basic ") or not name.endswith(" Energy"):
                continue
            etype = name.replace("Basic ", "").replace(" Energy", "").strip()
            if etype in basic_energy_types_seen or etype not in TYPE_KO:
                continue
            basic_energy_types_seen.add(etype)
            cid = f"energy-{etype.lower()}"
            compiled_cards[cid] = {
                "id": cid,
                "raw_id": c["id"],
                "name": TRAINER_AND_ENERGY_KO.get(name, f"기본 {TYPE_KO[etype]} 에너지"),
                "en_name": name,
                "category": "energy",
                "subtype": "basic",
                "subtypes": ["Basic"],
                "regulation_mark": "Basic",
                "set_id": "sve",
                "set_name": "Basic Energy",
                "number": c.get("number", ""),
                "rarity": "Common",
                "is_ace_spec": False,
                "unlimited_copies": True,
                "provides": [etype],
                "energy_type": etype,
                "image": c.get("images", {}).get("small", ""),
                "image_large": c.get("images", {}).get("large", ""),
                "text": f"{TYPE_KO[etype]} 에너지를 1개 제공한다. (덱에 매수 제한 없이 넣을 수 있다.)",
                "en_text": f"Provides 1 {etype} Energy.",
                "func_group": f"Energy|{name}",
            }

    # 2. Compile all 3,219 H, I, and J cards
    for f in sorted(CACHE_DIR.glob("set_*.json")):
        sid = f.stem.replace("set_", "")
        set_name = sets_meta.get(sid, sid)
        for c in json.loads(f.read_text("utf-8")):
            rm = c.get("regulationMark")
            if rm not in ("H", "I", "J"):
                continue

            cid = c["id"]
            en_name = c["name"].strip()
            supertype = c.get("supertype", "")
            raw_subtypes = c.get("subtypes", [])
            is_ace_spec = "ACE SPEC" in raw_subtypes
            img_small = c.get("images", {}).get("small", "")
            img_large = c.get("images", {}).get("large", "") or img_small

            if supertype == "Pokémon":
                dex_nums = c.get("nationalPokedexNumbers") or []
                ko_name = translate_pokemon_name(en_name, dex_nums, dex_to_ko, en_sp_to_ko)
                stage = "basic"
                if "Stage 1" in raw_subtypes:
                    stage = "stage1"
                elif "Stage 2" in raw_subtypes:
                    stage = "stage2"

                is_ex = "ex" in raw_subtypes
                is_mega = "MEGA" in raw_subtypes
                is_tera = "Tera" in raw_subtypes
                is_ancient = "Ancient" in raw_subtypes
                is_future = "Future" in raw_subtypes
                rules_list = c.get("rules") or []
                # Double-check Tera bench immunity from rules text too (some SV5/SV6 Tera cards put it in rules)
                if any("As long as this Pokémon is on your Bench, prevent all damage" in r for r in rules_list):
                    is_tera = True

                prize_value = 3 if (is_mega and is_ex) else (2 if is_ex else 1)
                ptype = (c.get("types") or ["Colorless"])[0]
                hp = int(c.get("hp") or 60)

                evolves_from_en = c.get("evolvesFrom")
                evolves_from_ko = None
                if evolves_from_en:
                    evolves_from_ko = TRAINER_AND_ENERGY_KO.get(evolves_from_en) or translate_pokemon_name(
                        evolves_from_en, [], dex_to_ko, en_sp_to_ko
                    )

                owner = None
                m_own = re.match(r"^([A-Za-z ]+?)['’]s\s+", en_name)
                if m_own:
                    owner = m_own.group(1)

                weakness = None
                if c.get("weaknesses"):
                    weakness = c["weaknesses"][0].get("type")
                resistance = None
                if c.get("resistances"):
                    resistance = c["resistances"][0].get("type")
                retreat_cost = int(c.get("convertedRetreatCost") or len(c.get("retreatCost") or []))

                abilities = []
                for ab in c.get("abilities") or []:
                    ab_en_name = ab.get("name", "")
                    ab_en_text = ab.get("text", "")
                    abilities.append({
                        "name": ab_en_name,
                        "en_name": ab_en_name,
                        "type": ab.get("type", "Ability"),
                        "text": translate_rule_text_ko(ab_en_text),
                        "en_text": ab_en_text,
                    })

                attacks = []
                for atk in c.get("attacks") or []:
                    atk_en = atk.get("name", "")
                    atk_ko = en_move_to_ko.get(atk_en.lower(), atk_en)
                    dmg_raw = str(atk.get("damage") or "")
                    base_dmg, dmg_mod = parse_damage_str(dmg_raw)
                    atk_en_text = atk.get("text") or ""
                    attacks.append({
                        "name": atk_ko,
                        "en_name": atk_en,
                        "cost": atk.get("cost") or [],
                        "damage": base_dmg,
                        "damage_raw": dmg_raw,
                        "damage_mod": dmg_mod,
                        "text": translate_rule_text_ko(atk_en_text),
                        "en_text": atk_en_text,
                    })

                fallback_art = f"{ARTWORK_BASE}/{dex_nums[0]}.png" if dex_nums else ""
                atk_sig = "|".join(f"{a['en_name']}:{a['damage_raw']}" for a in attacks)
                ab_sig = "|".join(a["en_name"] for a in abilities)

                compiled_cards[cid] = {
                    "id": cid,
                    "name": ko_name,
                    "en_name": en_name,
                    "category": "pokemon",
                    "stage": stage,
                    "subtypes": raw_subtypes,
                    "species": en_name,
                    "evolves_from": evolves_from_en,
                    "evolves_from_name": evolves_from_ko,
                    "type": ptype,
                    "hp": hp,
                    "prize_value": prize_value,
                    "is_ex": is_ex,
                    "is_mega": is_mega,
                    "is_tera": is_tera,
                    "is_ancient": is_ancient,
                    "is_future": is_future,
                    "is_ace_spec": False,
                    "owner": owner,
                    "weakness": weakness,
                    "resistance": resistance,
                    "retreat_cost": retreat_cost,
                    "regulation_mark": rm,
                    "set_id": sid,
                    "set_name": set_name,
                    "number": c.get("number", ""),
                    "rarity": c.get("rarity", ""),
                    "image": img_small,
                    "image_large": img_large,
                    "fallback_image": fallback_art,
                    "ability": abilities[0] if abilities else None,
                    "abilities": abilities,
                    "attacks": attacks,
                    "rules": [translate_rule_text_ko(r) for r in rules_list if r],
                    "unlimited_copies": False,
                    "func_group": f"PKM|{en_name}|{hp}|{ptype}|{atk_sig}|{ab_sig}",
                }

            elif supertype == "Trainer":
                ko_name = TRAINER_AND_ENERGY_KO.get(en_name, en_name)
                if "Supporter" in raw_subtypes:
                    subtype = "supporter"
                elif "Pokémon Tool" in raw_subtypes or "Technical Machine" in raw_subtypes:
                    subtype = "tool"
                elif "Stadium" in raw_subtypes:
                    subtype = "stadium"
                else:
                    subtype = "item"

                raw_rules = c.get("rules") or []
                # Filter boilerplate subtype rules to get pure effect text
                effect_lines_en = [
                    r for r in raw_rules
                    if not r.startswith("You may play any number of Item")
                    and not r.startswith("You may play only 1 Supporter")
                    and not r.startswith("You may attach any number of Pokémon Tool")
                    and not r.startswith("You may play only 1 Stadium")
                    and not r.startswith("ACE SPEC:")
                    and "can't have more than 1 ACE SPEC" not in r
                ]
                en_text = " ".join(" ".join(r.split()) for r in effect_lines_en)
                ko_text = translate_rule_text_ko(en_text)
                is_fossil = "Play this card as if it were a" in en_text and "Basic" in en_text
                is_tm = en_name.startswith("Technical Machine:")

                compiled_cards[cid] = {
                    "id": cid,
                    "name": ko_name,
                    "en_name": en_name,
                    "category": "trainer",
                    "subtype": subtype,
                    "subtypes": raw_subtypes,
                    "is_ace_spec": is_ace_spec,
                    "is_ancient": "Ancient" in raw_subtypes,
                    "is_future": "Future" in raw_subtypes,
                    "is_fossil": is_fossil,
                    "is_tm": is_tm,
                    "regulation_mark": rm,
                    "set_id": sid,
                    "set_name": set_name,
                    "number": c.get("number", ""),
                    "rarity": c.get("rarity", ""),
                    "image": img_small,
                    "image_large": img_large,
                    "text": ko_text,
                    "en_text": en_text,
                    "unlimited_copies": False,
                    "func_group": f"TRN|{en_name}",
                }

            elif supertype == "Energy":
                ko_name = TRAINER_AND_ENERGY_KO.get(en_name, en_name)
                raw_rules = [r for r in (c.get("rules") or []) if "ACE SPEC" not in r]
                en_text = " ".join(" ".join(r.split()) for r in raw_rules)
                ko_text = translate_rule_text_ko(en_text)

                # Determine default provided energy type(s)
                provides = ["Colorless"]
                energy_type = "Colorless"
                for t_en in TYPE_KO:
                    if f"provides {t_en} Energy" in en_text:
                        provides = [t_en]
                        energy_type = t_en
                        break
                if "every type of Energy" in en_text:
                    provides = ["Any"]
                    energy_type = "Rainbow"

                compiled_cards[cid] = {
                    "id": cid,
                    "name": ko_name,
                    "en_name": en_name,
                    "category": "energy",
                    "subtype": "special",
                    "subtypes": raw_subtypes or ["Special"],
                    "is_ace_spec": is_ace_spec,
                    "regulation_mark": rm,
                    "set_id": sid,
                    "set_name": set_name,
                    "number": c.get("number", ""),
                    "rarity": c.get("rarity", ""),
                    "provides": provides,
                    "energy_type": energy_type,
                    "image": img_small,
                    "image_large": img_large,
                    "text": ko_text,
                    "en_text": en_text,
                    "unlimited_copies": False,
                    "func_group": f"ENG|{en_name}",
                }

    out_path = DATA_DIR / "hij_cards.json"
    out_path.write_text(json.dumps(compiled_cards, ensure_ascii=False), "utf-8")
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"Compiled {len(compiled_cards)} total cards into {out_path} ({size_mb:.2f} MB)")


if __name__ == "__main__":
    main()
