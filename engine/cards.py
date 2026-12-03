"""
H / I / J Standard Regulation Card Database Loader, Meta Preset Decks, and Offline Deck Validator.
Loads all 3,227 cards (H, I, J blocks + 8 Basic Energies) compiled in data/hij_cards.json.
"""

import json
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "hij_cards.json"

CARDS: Dict[str, dict] = json.loads(DATA_FILE.read_text("utf-8"))

# Build pre-evolution map so Rare Candy can verify Basic -> Stage 1 -> Stage 2 chains accurately!
STAGE1_PARENTS: Dict[str, Set[str]] = {}
for _c in CARDS.values():
    if _c["category"] == "pokemon" and _c.get("stage") == "stage1" and _c.get("evolves_from"):
        STAGE1_PARENTS.setdefault(_c["en_name"], set()).add(_c["evolves_from"])


def can_rare_candy_evolve(basic_en_name: str, stage2_card: dict) -> bool:
    """Checks if a Basic Pokémon can evolve directly into stage2_card via Rare Candy."""
    if stage2_card.get("category") != "pokemon" or stage2_card.get("stage") != "stage2":
        return False
    mid_stage1 = stage2_card.get("evolves_from")
    if not mid_stage1:
        return False
    return basic_en_name in STAGE1_PARENTS.get(mid_stage1, set())


def expand_deck_recipe(recipe: Dict[str, int]) -> List[str]:
    cards: List[str] = []
    for card_id, count in recipe.items():
        cards.extend([card_id] * count)
    return cards


PRESET_DECKS: List[dict] = [
    {
        "id": "hij-dragapult-dusknoir",
        "name": "🐉 [H·I] 드래펄트 ex & 야느와르몽",
        "theme_type": "Dragon",
        "cover_card": "sv6-130",
        "description": "드래런치의 '정찰 지령'으로 패를 보충하고, 야느와르몽의 '커스드봄(데미지 카운터 13개)'과 드래펄트 ex의 '스펙터다이브(200 + 벤치 카운터 6개)'로 다중 프라이즈를 쓸어담는 티어 1 덱입니다.",
        "cards": expand_deck_recipe({
            # Pokémon (20)
            "me2pt5-158": 4,   # 드라꼰 (Dreepy)
            "me2pt5-159": 4,   # 드래런치 (Drakloak - Recon Directive)
            "sv6-130": 3,      # 드래펄트 ex (Dragapult ex - Tera)
            "sv6pt5-18": 3,    # 해골몽 (Duskull)
            "sv6pt5-19": 1,    # 미라몽 (Dusclops)
            "sv6pt5-20": 2,    # 야느와르몽 (Dusknoir - Cursed Blast)
            "me2pt5-142": 1,   # 기로치 ex (Fezandipiti ex - Flip the Script)
            "sv6-141": 1,      # 붉은달 다투곰 ex (Bloodmoon Ursaluna ex)
            "me2pt5-171": 1,   # 스핀로토무 (Fan Rotom)
            # Trainers (31)
            "me1-119": 4,      # 릴리에의 결심 (Lillie's Determination)
            "me1-114": 3,      # 보스의 지령 (Boss's Orders)
            "sv7-133": 2,      # 아카마 (Crispin)
            "me3-76": 2,       # 저지맨 (Judge)
            "me1-167": 4,      # 친친포핀 (Buddy-Buddy Poffin)
            "me1-131": 4,      # 하이퍼볼 (Ultra Ball)
            "me1-125": 3,      # 이상한사탕 (Rare Candy)
            "me1-173": 2,      # 밤의 들것 (Night Stretcher)
            "sv8-189": 2,      # 테라오브 (Tera Orb)
            "me1-130": 1,      # 포켓몬 교체 (Switch)
            "sv5-159": 1,      # 긴급보드 (Rescue Board - Tool)
            "me2pt5-186": 1,   # 카운터게인 (Counter Gain - Tool)
            "me2pt5-261": 2,   # 재밍타워 (Jamming Tower - Stadium)
            # Energy (9) — includes ACE SPEC Neo Upper Energy!
            "sv5-162": 1,      # 네오어퍼 에너지 (ACE SPEC)
            "sv6-226": 2,      # 루미너스 에너지
            "energy-psychic": 3,
            "energy-fire": 3,
        }),
    },
    {
        "id": "hij-terapagos-noctowl",
        "name": "💎 [H·I] 테라파고스 ex & 대공동 야부엉",
        "theme_type": "Colorless",
        "cover_card": "sv7-128",
        "description": "스타디움 '제로의 대공동'으로 벤치를 최대 8마리까지 확장하고, '보석찾기' 야부엉으로 원하는 트레이너스 2장을 확정 서치하며 테라파고스 ex의 240 타점 '유니언비트'로 압도합니다.",
        "cards": expand_deck_recipe({
            # Pokémon (20)
            "sv7-128": 3,      # 테라파고스 ex (Terapagos ex - Tera)
            "sv7-114": 4,      # 부우부 (Hoothoot)
            "sv7-115": 4,      # 야부엉 (Noctowl - Jewel Seeker)
            "me2pt5-171": 2,   # 스핀로토무 (Fan Rotom - Fan Call)
            "sv7-119": 2,      # 버프론 (Bouffalant - Curly Wall)
            "me2pt5-142": 1,   # 기로치 ex (Fezandipiti ex)
            "sv6-141": 1,      # 붉은달 다투곰 ex
            "sv6pt5-18": 1,    # 해골몽
            "sv6pt5-20": 1,    # 야느와르몽
            "me2pt5-99": 1,    # 이야후 (Munkidori)
            # Trainers (32)
            "me1-119": 4,      # 릴리에의 결심
            "me1-114": 3,      # 보스의 지령
            "sv7-132": 1,      # 브라이어 (Briar)
            "sv6-145": 2,      # 시유 (Carmine)
            "me1-167": 4,      # 친친포핀
            "me1-131": 4,      # 하이퍼볼
            "me1-173": 2,      # 밤의 들것
            "me2pt5-189": 2,   # 유리나팔 (Glass Trumpet)
            "me1-125": 1,      # 이상한사탕
            "me1-130": 2,      # 포켓몬 교체
            "sv7-142": 1,      # 반짝이는 결정 (Sparkling Crystal - ACE SPEC Tool)
            "me1-166": 2,      # 풍선 (Air Balloon - Tool)
            "sv7-131": 4,      # 제로의 대공동 (Area Zero Underdepths - Stadium)
            # Energy (8)
            "sv8-252": 3,      # 제트 에너지 (Jet Energy)
            "sv6-226": 2,      # 루미너스 에너지
            "energy-water": 1,
            "energy-lightning": 1,
            "energy-darkness": 1,
        }),
    },
    {
        "id": "hij-raging-bolt-ogerpon",
        "name": "⚡ [H·I] 날뛰는우레 ex & 벽록 오거폰 ex",
        "theme_type": "Dragon",
        "cover_card": "sv5-123",
        "description": "벽록의 가면 오거폰 ex의 '벽록의 춤'과 아카마로 필드에 기본 에너지를 대량 공급하고, 날뛰는우레 ex의 '극뢰폭풍(에너지 트래쉬 × 70)'으로 280~350 데미지 원턴킬을 노립니다.",
        "cards": expand_deck_recipe({
            # Pokémon (14)
            "sv5-123": 4,      # 날뛰는우레 ex (Raging Bolt ex - Ancient)
            "sv6-25": 4,       # 벽록의 가면 오거폰 ex (Teal Mask Ogerpon ex - Tera)
            "me2pt5-142": 1,   # 기로치 ex
            "sv6-141": 1,      # 붉은달 다투곰 ex
            "sv7-114": 2,      # 부우부
            "sv7-115": 2,      # 야부엉
            # Trainers (32)
            "sv7-133": 4,      # 아카마 (Crispin)
            "me1-119": 3,      # 릴리에의 결심
            "me1-114": 3,      # 보스의 지령
            "me3-76": 1,       # 저지맨
            "me1-131": 4,      # 하이퍼볼
            "sv6-143": 3,      # 벌레잡기세트 (Bug Catching Set)
            "me4-108": 3,      # 에너지 회수 (Energy Retrieval)
            "me1-173": 2,      # 밤의 들것
            "sv5-157": 1,      # 프라임캐처 (Prime Catcher - ACE SPEC)
            "me1-130": 2,      # 포켓몬 교체
            "me1-166": 2,      # 풍선 (Tool)
            "sv7-131": 4,      # 제로의 대공동 (Stadium)
            # Energy (14)
            "energy-grass": 8,
            "energy-lightning": 3,
            "energy-fighting": 3,
        }),
    },
    {
        "id": "hij-ns-zoroark",
        "name": "🌑 [I·J] N의 조로아크 ex & N의 불비달마",
        "theme_type": "Darkness",
        "cover_card": "me2pt5-137",
        "description": "I블록 핵심 기믹인 'N의 포켓몬' 시너지 덱! N의 조로아크 ex의 '거래'로 매 턴 2드로우를 보고 '나이트조커'로 벤치의 N의 레시라무·N의 불비달마 기술을 복사해 구사합니다.",
        "cards": expand_deck_recipe({
            # Pokémon (18)
            "me2pt5-136": 4,   # N의 조로아
            "me2pt5-137": 4,   # N의 조로아크 ex (Trade + Night Joker)
            "me2pt5-32": 3,    # N의 달막화
            "me2pt5-33": 3,    # N의 불비달마 (Back Draft / Flamebody Cannon)
            "me2pt5-154": 2,   # N의 레시라무 (Powerful Rage / Virtuous Flame)
            "me2pt5-142": 1,   # 기로치 ex
            "sv6-141": 1,      # 붉은달 다투곰 ex
            # Trainers (32)
            "me1-119": 4,      # 릴리에의 결심
            "me1-114": 3,      # 보스의 지령
            "sv6-145": 2,      # 시유
            "me3-76": 2,       # 저지맨
            "me1-167": 4,      # 친친포핀
            "me1-131": 4,      # 하이퍼볼
            "me2pt5-195": 4,   # N의 포인트업 (N's PP Up)
            "me1-173": 2,      # 밤의 들것
            "sv6-165": 1,      # 언페어스탬프 (Unfair Stamp - ACE SPEC)
            "me2pt5-186": 2,   # 카운터게인 (Tool)
            "sv9-152": 4,      # N의 성 (N's Castle - Stadium: N's Pokemon 0 retreat!)
            # Energy (10)
            "energy-darkness": 7,
            "energy-fire": 3,
        }),
    },
    {
        "id": "hij-mega-charizard-xy",
        "name": "🔥 [I·J] 메가리자몽 X & Y ex 초화력",
        "theme_type": "Fire",
        "cover_card": "me2pt5-22",
        "description": "360 HP 메가진화 포켓몬 ex 덱! '불뿜기꾼'으로 기본 불꽃 에너지를 최대 7장 서치하고, 메가리자몽 X ex의 '인페르노 X(90×)'와 J블록 메가리자몽 Y ex의 280 저격 '익스플로전 Y'로 제압합니다.",
        "cards": expand_deck_recipe({
            # Pokémon (16)
            "me2pt5-20": 4,    # 파이리 (J)
            "me2pt5-21": 2,    # 리자드 (J)
            "me2-13": 2,       # 메가리자몽 X ex (I - 360 HP, 3 Prizes)
            "me2pt5-22": 2,    # 메가리자몽 Y ex (J - 360 HP, 3 Prizes)
            "me2-14": 2,       # 파이어 (Fighting Wings)
            "sv6-40": 2,       # 화로의 가면 오거폰 ex (Tera)
            "me2pt5-142": 1,   # 기로치 ex
            "me2pt5-171": 1,   # 스핀로토무
            # Trainers (30)
            "me2-89": 3,       # 불뿜기꾼 (Firebreather - Search 7 Fire Energy!)
            "me1-119": 4,      # 릴리에의 결심
            "me1-114": 3,      # 보스의 지령
            "me1-167": 3,      # 친친포핀
            "me1-131": 4,      # 하이퍼볼
            "me1-125": 4,      # 이상한사탕
            "me4-108": 3,      # 에너지 회수
            "me1-173": 2,      # 밤의 들것
            "me1-130": 1,      # 포켓몬 교체
            "sv5-157": 1,      # 프라임캐처 (ACE SPEC)
            "me1-166": 2,      # 풍선 (Tool)
            # Energy (14)
            "energy-fire": 14,
        }),
    },
    {
        "id": "hij-mega-lucario-fighting",
        "name": "✊ [I·J] 메가루카리오 ex & 파이팅공",
        "theme_type": "Fighting",
        "cover_card": "me1-77",
        "description": "1진화 340 HP 메가루카리오 ex의 '파동잽(130 + 트래쉬 격투 에너지 3장 벤치 가속)'과 '메가브레이브(270)'에 '프리미엄파워프로(+30)'를 더해 300+ 타점을 뽑아내는 고속 격투 덱입니다.",
        "cards": expand_deck_recipe({
            # Pokémon (15)
            "me1-76": 4,       # 리오르
            "me1-77": 4,       # 메가루카리오 ex (340 HP, 3 Prizes)
            "sv6-141": 1,      # 붉은달 다투곰 ex
            "me2pt5-142": 1,   # 기로치 ex
            "sv7-114": 2,      # 부우부
            "sv7-115": 2,      # 야부엉
            "me2pt5-171": 1,   # 스핀로토무
            # Trainers (33)
            "me1-119": 4,      # 릴리에의 결심
            "me1-114": 3,      # 보스의 지령
            "sv6-145": 2,      # 시유
            "me1-116": 4,      # 격투의 징 (Fighting Gong)
            "me1-124": 4,      # 프리미엄파워프로 (Premium Power Pro +30 Fighting dmg)
            "me1-131": 4,      # 하이퍼볼
            "me1-167": 3,      # 친친포핀
            "me1-173": 2,      # 밤의 들것
            "me1-130": 2,      # 포켓몬 교체
            "me1-166": 2,      # 풍선 (Tool)
            "sv6-165": 1,      # 언페어스탬프 (ACE SPEC)
            "me2pt5-261": 2,   # 재밍타워 (Stadium)
            # Energy (12)
            "energy-fighting": 12,
        }),
    },
]


def validate_deck(card_ids: List[str]) -> Tuple[bool, Optional[str]]:
    """
    Validates an official 60-card H/I/J Standard Pokémon TCG deck:
    1. Exactly 60 cards.
    2. All card IDs must exist in CARDS (H, I, J regulation marks + Basic Energy).
    3. At least 1 Basic Pokémon in the deck.
    4. Maximum 4 copies of cards with the exact same card name (en_name), except Basic Energy.
    5. Maximum 1 ACE SPEC card total across the entire deck.
    """
    if not isinstance(card_ids, list):
        return False, "덱 데이터 형식이 올바르지 않습니다."
    if len(card_ids) != 60:
        return False, f"정통 포켓몬 TCG 덱은 정확히 60장이어야 합니다 (현재 {len(card_ids)}장)."

    has_basic = False
    name_counts: Dict[str, int] = {}
    ace_spec_cards: List[str] = []

    for cid in card_ids:
        card = CARDS.get(cid)
        if not card:
            return False, f"H·I·J 레귤레이션 DB에 존재하지 않는 카드 ID입니다: {cid}"
        if card["category"] == "pokemon" and card.get("stage") == "basic":
            has_basic = True
        if card.get("is_ace_spec"):
            ace_spec_cards.append(card["name"])
            if len(ace_spec_cards) > 1:
                return False, f"ACE SPEC 카드는 덱에 총 1장만 넣을 수 있습니다 ({', '.join(ace_spec_cards)})."
        if not card.get("unlimited_copies", False):
            canon = card["en_name"]
            name_counts[canon] = name_counts.get(canon, 0) + 1
            if name_counts[canon] > 4:
                return False, f"'{card['name']}' 카드는 덱에 최대 4장까지만 넣을 수 있습니다 (현재 {name_counts[canon]}장)."

    if not has_basic:
        return False, "덱에는 최소 1장 이상의 '기본(Basic) 포켓몬'이 포함되어야 합니다."

    return True, None
