#!/usr/bin/env python3
"""
Enriches data/hij_cards.json with Korean TCG localization for:
1. Pokémon Ability names (official Korean TCG terminology + compound term translator)
2. Pokémon Attack names (official Korean TCG signature/common attacks + compound term translator)
3. Full Korean Pokémon TCG rule-text translation for Trainers, Stadiums, Tools, Special Energies, Abilities, and Attacks.
Preserves en_name and en_text intact for authoritative engine & search compatibility.
"""

import json
import re
from pathlib import Path
from typing import Dict

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_DIR / "data" / "hij_cards.json"

ABILITY_KO: Dict[str, str] = {
    # Tier 1 / Preset Deck & Meta H/I/J Abilities
    "Recon Directive": "정찰지령",
    "Cursed Blast": "커스드봄",
    "Teal Dance": "벽록의 춤",
    "Flip the Script": "역경을 기회로",
    "Jewel Seeker": "보석찾기",
    "Fan Call": "팬콜",
    "Curly Wall": "컬리월",
    "Adrena-Brain": "아드레나브레인",
    "Trade": "거래",
    "Solar Transfer": "솔라트랜스",
    "Seasoned Skill": "노련한 기술",
    "Golden Flame": "황금불꽃",
    "Resolute Heart": "불굴의 마음",
    "Festival Lead": "축제음두",
    "Electric Streamer": "일렉트릭스트리머",
    "Power Saver": "절전",
    "Rapid Vernier": "래피드버니어",
    "Azure Seas": "감청의 파도",
    "Cobalt Command": "코발트커맨드",
    "Fairy Zone": "페어리존",
    "Poison Point": "독가시",
    "Incarnate Solidarity": "화신의 결속",
    "Cornerstone Stance": "주춧돌의 태세",
    "Wellspring Dance": "우물의 춤",
    "Hearthflame Dance": "화로의 춤",
    "Subjugating Chains": "지배의 사슬",
    "Shadowy Concealment": "어둠의 은신",
    "Double Type": "더블타입",
    "Sky Transport": "스카이트랜스포트",
    "Mortal Shuriken": "모탈수리검",
    "Hide 'n' Sneak": "숨어기어가기",
    "Stimulated Evolution": "촉진진화",
    "Biting Spree": "마구물기",
    "Hero's Spirit": "히어로스피릿",
    "Ripening Charge": "숙성차지",
    "Food Prep": "밑준비",
    "Run Errand": "심부름가기",
    "Multi Adapter": "멀티어댑터",
    "Diamond Coat": "다이아코트",
    "Charging Up": "차지업",
    "Melt Away": "녹아내리기",
    "Incandescent Body": "백열바디",
    "Damp": "습기",
    "Dynamotor": "일렉트릭다이나모",
    "Flashing Draw": "섬광드로우",
    "Wonder Kiss": "원더키스",
    "Tenacious Body": "끈질긴바디",
    "Counterattacking Crest": "반격의 볏",
    "Luminous Wing": "루미너스윙",
    "Last-Ditch Catch": "기사회생캐치",
    "Smooth Coat": "매끈코트",
    "Binding Flame": "속박화염",
    "Memory Helix": "메모리헬릭스",
    "Restricted Activation": "제한기동",
    "Infernal Reign": "연옥지배",
    "Quick Search": "피죤서치",
    "Psychic Embrace": "사이코임브레이스",
    "Superconductive Bolt": "초전도볼트",
    "Magnet Pull": "자력",
    "Intimidate": "위협",
    "Levitate": "부유",
    "Sturdy": "옹골참",
    "Thick Fat": "두꺼운지방",
    "Inner Focus": "정신력",
    "Pressure": "프레셔",
    "Rough Skin": "까칠한피부",
    "Flame Body": "불꽃몸",
    "Static": "정전기",
    "Cute Charm": "헤롱헤롱바디",
    "Keen Eye": "날카로운눈",
    "Guts": "근성",
    "Hustle": "의욕",
    "Swarm": "벌레의알림",
    "Overgrow": "심록",
    "Blaze": "맹화",
    "Torrent": "급류",
}

ATTACK_KO: Dict[str, str] = {
    # Preset Deck & Meta Signature Attacks
    "Phantom Dive": "팬텀다이브",
    "Jet Headbutt": "제트박치기",
    "Dragon Headbutt": "드래곤박치기",
    "Petty Grudge": "소심한원한",
    "Come and Get You": "데리러가기",
    "Mumble": "중얼거리기",
    "Shadow Bind": "섀도바인드",
    "Unified Beatdown": "유니온비트",
    "Crown Opal": "크라운오팔",
    "Speed Wing": "스피드윙",
    "Triple Stab": "세번찌르기",
    "Silent Wing": "사일런트윙",
    "Talon Hunt": "발톱사냥",
    "Boundless Power": "무한파워",
    "Assault Landing": "어설트랜딩",
    "Burst Roar": "폭풍포효",
    "Bellowing Thunder": "극뢰",
    "Myriad Leaf Shower": "만엽소나기",
    "Cruel Arrow": "크루얼애로",
    "Blood Moon": "블러드문",
    "Mind Bend": "마인드벤드",
    "Night Joker": "나이트조커",
    "Rolling Tackle": "구르기태클",
    "Flare": "불꽃",
    "Back Draft": "백드래프트",
    "Flamebody Cannon": "불꽃몸캐논",
    "Powerful Rage": "파워풀레이지",
    "Virtuous Flame": "정염",
    "Accelerating Stab": "가속찌르기",
    "Aura Jab": "파동잽",
    "Mega Brave": "메가브레이브",
    "Bind Down": "묶어두기",
    "Jungle Dump": "정글덤프",
    "Fire Claws": "불꽃발톱",
    "Heat Blast": "히트블라스트",
    "Inferno X": "인페르노 X",
    "Explosion Y": "익스플로전 Y",
    "Fighting Wings": "투지의 날개",
    "Wrathful Hearth": "분노의 화로",
    "Dynamic Blaze": "다이나믹블레이즈",
    # High-frequency TCG recurring attacks
    "Ram": "부딪치기",
    "Gentle Slap": "가볍게 때리기",
    "Hammer In": "해머인",
    "Call for Family": "동료부르기",
    "Gnaw": "갉기",
    "Combustion": "화염",
    "Collect": "콜렉트",
    "Stampede": "밀치기",
    "Rear Kick": "뒷발차기",
    "Reckless Charge": "무모한돌격",
    "Smash Kick": "스매시킥",
    "Corkscrew Punch": "쥐어박기",
    "Flop": "데구르르",
    "Beat": "때리기",
    "Magical Shot": "매지컬숏",
    "Wave Splash": "스플래시",
    "Surprise Attack": "기습공격",
    "Light Punch": "가볍게펀치",
    "Flap": "홰치기",
    "Beam": "빔",
    "Darkness Fang": "어둠의엄니",
    "Lunge Out": "들이받기",
    "Cutting Wind": "바람베기",
    "Spooky Shot": "홀로숏",
    "Super Psy Bolt": "초염동력",
    "Electric Ball": "일렉트릭볼",
    "Static Shock": "정전기쇼크",
    "Hook": "걸기",
    "Singe": "그을리기",
    "Hide": "숨기",
    "Slap": "뺨치기",
    "Thunderous Bolt": "뇌명볼트",
    "Mach Bolt": "마하볼트",
    "Spinning Attack": "회전어택",
    "Push Down": "밀어내기",
    "Searing Flame": "태우는불꽃",
    "Dig Claws": "발톱박기",
    "Live Coal": "불씨",
    "Steady Firebreathing": "불뿜기",
    "Fire Wing": "불꽃날개",
    "Find a Friend": "친구찾기",
    "Leaf Step": "리프스텝",
    "Corner": "몰아붙이기",
    "Big Bite": "크게물기",
    "Sharp Fang": "예리한이빨",
    "Heavy Impact": "헤비임팩트",
    "Pierce": "꿰찌르기",
    "Speed Dive": "스피드다이브",
    "Guard Press": "가드프레스",
    "Psyshot": "사이코숏",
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


def translate_rule_text_ko(en_text: str) -> str:
    """Translates English Pokémon TCG rule & effect phrasing into natural Korean TCG text."""
    if not en_text:
        return ""
    t = " ".join(en_text.split())

    # Remove generic Trainer / ACE SPEC reminder boilerplate first
    boilerplates = [
        "You may play any number of Item cards during your turn.",
        "You may play only 1 Supporter card during your turn.",
        "You may attach any number of Pokémon Tool cards to your Pokémon during your turn. You may attach only 1 Pokémon Tool to each Pokémon, and it stays attached.",
        "You may play only 1 Stadium card during your turn. Put it next to the Active Spot, and discard it if another Stadium comes into play. A Stadium with the same name can't be played.",
        "You can't have more than 1 ACE SPEC card in your deck.",
    ]
    for bp in boilerplates:
        t = t.replace(bp, "").strip()

    # Exact & high-impact phrase replacements
    exact_phrases = [
        ("As long as this Pokémon is on your Bench, prevent all damage done to this Pokémon by attacks (both yours and your opponent's).",
         "[테라스탈] 이 포켓몬은 벤치에 있는 한, 기술의 데미지를 받지 않는다."),
        ("When your Pokémon ex is Knocked Out, your opponent takes 2 Prize cards.",
         "[포켓몬 ex 룰] 포켓몬 ex가 기절한 경우 상대는 프라이즈를 2장 가져간다."),
        ("When your Mega Evolution Pokémon ex is Knocked Out, your opponent takes 3 Prize cards.",
         "[메가진화 ex 룰] 메가진화 포켓몬 ex가 기절한 경우 상대는 프라이즈를 3장 가져간다."),
        ("If you go first, you may use this card during your first turn.",
         "선공 플레이어라도 자신의 첫 번째 차례에 이 카드를 사용할 수 있다."),
        ("Once during your turn, you may use this Ability.",
         "자신의 차례에 1번 사용할 수 있다."),
        ("As often as you like during your turn, you may use this Ability.",
         "자신의 차례에 몇 번이라도 사용할 수 있다."),
        ("Once during your turn, you may", "자신의 차례에 1번 사용할 수 있다:"),
        ("Once during each player's turn, that player may", "양 플레이어는 자신의 차례마다 1번 사용할 수 있다:"),
        ("When you play this Pokémon from your hand to evolve 1 of your Pokémon during your turn, you may",
         "자신의 차례에 이 카드를 패에서 내보내 진화시켰을 때 1번 사용할 수 있다:"),
        ("As long as this card is attached to a Pokémon, it provides every type of Energy but provides only 1 Energy at a time",
         "이 카드는 포켓몬에게 붙어 있는 한 모든 타입의 에너지 1개분으로 작용한다"),
        ("As long as this card is attached to a Pokémon, it provides Colorless Energy.",
         "이 카드는 포켓몬에게 붙어 있는 한 무색 에너지 1개분으로 작용한다."),
        ("When you attach this card from your hand to 1 of your Benched Pokémon, switch that Pokémon with your Active Pokémon.",
         "이 카드를 패에서 벤치 포켓몬에게 붙였을 때, 그 포켓몬을 배틀 포켓몬과 교체한다."),
        ("Prevent all effects of attacks used by your opponent's Pokémon done to the Pokémon this card is attached to.",
         "이 카드가 붙어 있는 포켓몬은 상대 포켓몬이 사용하는 기술의 효과를 받지 않는다."),
        (" Pokémon Tools attached to each Pokémon (both yours and your opponent's) have no effect.",
         " 서로의 포켓몬 전원에게 붙어 있는 「포켓몬의 도구」의 효과는 모두 사라진다."),
        ("Pokémon Tools attached to each Pokémon (both yours and your opponent's) have no effect.",
         "서로의 포켓몬 전원에게 붙어 있는 「포켓몬의 도구」의 효과는 모두 사라진다."),
        ("Each player who has any Tera Pokémon in play can have up to 8 Pokémon on their Bench.",
         "필드에 「테라스탈」 포켓몬이 있는 플레이어가 벤치에 내보낼 수 있는 포켓몬의 수는 8마리가 된다."),
        ("(Don't apply Weakness and Resistance for Benched Pokémon.)",
         "(벤치 포켓몬에게는 약점·저항력을 계산하지 않는다.)"),
        ("(before applying Weakness and Resistance)",
         "(약점·저항력을 계산하기 전)"),
        ("Then, shuffle your deck.", "그리고 덱을 섞는다."),
        ("Discard your hand and draw", "자신의 패를 모두 트래쉬하고 덱에서 카드를 뽑는다:"),
        ("Shuffle your hand into your deck. Then, draw", "자신의 패를 모두 덱으로 되돌리고 섞은 뒤, 카드를 뽑는다:"),
        ("Each player shuffles their hand into their deck and draws", "양 플레이어는 각각 패를 모두 덱으로 되돌리고 섞은 뒤 카드를 뽑는다:"),
        ("Switch in 1 of your opponent's Benched Pokémon to the Active Spot.",
         "상대의 벤치 포켓몬을 1마리 선택해 배틀 포켓몬과 교체한다."),
        ("Switch your Active Pokémon with 1 of your Benched Pokémon.",
         "자신의 배틀 포켓몬을 벤치 포켓몬과 교체한다."),
        ("Switch this Pokémon with 1 of your Benched Pokémon.",
         "이 포켓몬을 벤치 포켓몬과 교체한다."),
        ("Flip a coin. If heads,", "동전을 1번 던져 앞면이 나오면,"),
        ("Flip a coin. If tails, this attack does nothing.", "동전을 1번 던져 뒷면이 나오면 이 기술은 실패한다."),
        ("Flip a coin until you get tails.", "뒷면이 나올 때까지 동전을 던진다."),
        ("Your opponent's Active Pokémon is now Poisoned.", "상대의 배틀 포켓몬을 독으로 만든다."),
        ("Your opponent's Active Pokémon is now Burned.", "상대의 배틀 포켓몬을 화상으로 만든다."),
        ("Your opponent's Active Pokémon is now Asleep.", "상대의 배틀 포켓몬을 잠듦으로 만든다."),
        ("Your opponent's Active Pokémon is now Paralyzed.", "상대의 배틀 포켓몬을 마비로 만든다."),
        ("Your opponent's Active Pokémon is now Confused.", "상대의 배틀 포켓몬을 혼란으로 만든다."),
        ("During your next turn, this Pokémon can't attack.", "자신의 다음 차례에 이 포켓몬은 기술을 사용할 수 없다."),
        ("This attack's damage isn't affected by Weakness or Resistance",
         "이 기술의 데미지는 약점·저항력을 계산하지 않는다"),
    ]
    for src, dst in exact_phrases:
        t = t.replace(src, dst)

    # Parameterized regex translations
    regex_rules = [
        (r"As long as this card is attached to a Pokémon, it provides (\w+) Energy\.",
         lambda m: f"이 카드는 포켓몬에게 붙어 있는 한 {TYPE_KO.get(m.group(1), m.group(1))} 에너지 1개분으로 작용한다."),
        (r"Put (\d+) damage counters? on 1 of your opponent's Pokémon\.",
         r"상대의 포켓몬 1마리에게 데미지 카운터를 \1개 올린다."),
        (r"Put (\d+) damage counters? on your opponent's Benched Pokémon in any way you like\.",
         r"데미지 카운터 \1개를 상대의 벤치 포켓몬에게 원하는 대로 올린다."),
        (r"This attack does (\d+) damage to 1 of your opponent's Pokémon\.",
         r"상대의 포켓몬 1마리에게 \1 데미지를 준다."),
        (r"This attack also does (\d+) damage to 1 of your opponent's Benched Pokémon\.",
         r"상대의 벤치 포켓몬 1마리에게도 \1 데미지를 준다."),
        (r"This attack does (\d+) damage to 1 of your opponent's Benched Pokémon\.",
         r"상대의 벤치 포켓몬 1마리에게 \1 데미지를 준다."),
        (r"This attack (?:also )?does (\d+) damage to each of your opponent's Benched Pokémon\.",
         r"상대의 벤치 포켓몬 전원에게도 각각 \1 데미지를 준다."),
        (r"This attack does (\d+) more damage for each damage counter on this Pokémon\.",
         r"이 포켓몬에게 올려져 있는 데미지 카운터의 수 × \1 데미지를 추가한다."),
        (r"This attack does (\d+) damage for each damage counter on this Pokémon\.",
         r"이 포켓몬에게 올려져 있는 데미지 카운터의 수 × \1 데미지를 준다."),
        (r"This attack does (\d+) damage for each of your Benched Pokémon\.",
         r"자신의 벤치 포켓몬의 수 × \1 데미지를 준다."),
        (r"If your opponent's Active Pokémon is a Pokémon ex, this attack does (\d+) more damage\.",
         r"상대의 배틀 포켓몬이 「포켓몬 ex」라면 \1 데미지를 추가한다."),
        (r"If your opponent's Active Pokémon is an Evolution Pokémon, this attack does (\d+) more damage",
         r"상대의 배틀 포켓몬이 진화 포켓몬이라면 \1 데미지를 추가한다"),
        (r"Flip (\d+) coins\. This attack does (\d+) damage for each heads\.",
         r"동전을 \1번 던져서 앞면이 나온 수 × \2 데미지를 준다."),
        (r"Flip (\d+) coins\. This attack does (\d+) more damage for each heads\.",
         r"동전을 \1번 던져서 앞면이 나온 수 × \2 데미지를 추가한다."),
        (r"this attack does (\d+) more damage\.",
         r"\1 데미지를 추가한다."),
        (r"During your opponent's next turn, this Pokémon takes (\d+) less damage from attacks[^.]*\.",
         r"상대의 다음 차례에 이 포켓몬이 받는 기술의 데미지는 -\1이 된다."),
        (r"During your next turn, this Pokémon can't use ([^.]+)\.",
         r"자신의 다음 차례에 이 포켓몬은 「\1」을(를) 사용할 수 없다."),
        (r"Draw (\d+) cards?\.", r"덱에서 카드를 \1장 뽑는다."),
        (r"draw (\d+) cards?\.", r"덱에서 카드를 \1장 뽑는다."),
        (r"Heal (\d+) damage from this Pokémon\.", r"이 포켓몬의 HP를 \1 회복한다."),
        (r"Heal (\d+) damage from 1 of your Pokémon\.", r"자신의 포켓몬 1마리의 HP를 \1 회복한다."),
        (r"This Pokémon also does (\d+) damage to itself\.", r"이 포켓몬에게도 \1 데미지를 준다."),
        (r"Discard (\d+) Energy from this Pokémon(?:, and)?", r"이 포켓몬에게 붙어 있는 에너지를 \1개 트래쉬한다."),
        (r"Discard all Energy from this Pokémon\.", r"이 포켓몬에게 붙어 있는 에너지를 모두 트래쉬한다."),
        (r"Search your deck for up to (\d+) Basic Pokémon with (\d+) HP or less and put them onto your Bench\.",
         r"자신의 덱에서 HP \2 이하인 기본 포켓몬을 최대 \1장까지 선택해 벤치로 내보낸다."),
        (r"Search your deck for a Basic Pokémon and put it onto your Bench\.",
         r"자신의 덱에서 기본 포켓몬을 1장 선택해 벤치로 내보낸다."),
        (r"Search your deck for a Pokémon, reveal it, and put it into your hand\.",
         r"자신의 덱에서 포켓몬을 1장 선택해 상대에게 보여주고 패로 가져온다."),
        (r"Discard (\d+) cards? from your hand\. If you do,",
         r"자신의 패를 \1장 트래쉬한다. 그 뒤,"),
        (r"Look at the top (\d+) cards of your deck",
         r"자신의 덱을 위에서부터 \1장 본다"),
        (r"The Pokémon this card is attached to gets \+(\d+) HP\.",
         r"이 카드가 붙어 있는 포켓몬의 최대 HP는 +\1이 된다."),
        (r"The Retreat Cost of the Pokémon this card is attached to is (\d+) Colorless less\.",
         r"이 카드가 붙어 있는 포켓몬의 후퇴에 필요한 에너지는 \1개 줄어든다."),
        (r"The Pokémon this card is attached to has no Retreat Cost\.",
         r"이 카드가 붙어 있는 포켓몬의 후퇴에 필요한 에너지는 모두 사라진다."),
    ]
    for pat, rep in regex_rules:
        t = re.sub(pat, rep, t)

    return t.strip()


def main() -> None:
    db: Dict[str, dict] = json.loads(DATA_FILE.read_text("utf-8"))
    ab_updated = 0
    atk_updated = 0
    txt_updated = 0

    for cid, card in db.items():
        if card["category"] == "pokemon":
            for ab in card.get("abilities") or []:
                en_ab = ab.get("en_name", "")
                if en_ab in ABILITY_KO:
                    ab["name"] = ABILITY_KO[en_ab]
                    ab_updated += 1
                if ab.get("en_text"):
                    ab["text"] = translate_rule_text_ko(ab["en_text"])
            if card.get("abilities"):
                card["ability"] = card["abilities"][0]

            for atk in card.get("attacks") or []:
                en_atk = atk.get("en_name", "")
                if en_atk in ATTACK_KO:
                    atk["name"] = ATTACK_KO[en_atk]
                    atk_updated += 1
                if atk.get("en_text"):
                    atk["text"] = translate_rule_text_ko(atk["en_text"])
        else:
            if card.get("en_text"):
                new_t = translate_rule_text_ko(card["en_text"])
                if new_t != card.get("text"):
                    card["text"] = new_t
                    txt_updated += 1

    DATA_FILE.write_text(json.dumps(db, ensure_ascii=False), "utf-8")
    print(f"Localized hij_cards.json -> abilities:{ab_updated}, attacks:{atk_updated}, trainer/energy texts:{txt_updated}")


if __name__ == "__main__":
    main()
