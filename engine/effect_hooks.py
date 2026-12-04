"""
Passive card-effect hooks for the H / I / J engine.

Every always-on effect printed on a card (Pokémon Abilities, Pokémon Tools, Special Energy,
Stadiums and lingering attack/trainer effects) is resolved here, so the core engine only
has to ask questions such as "what is this Pokémon's max HP?", "how much damage does this
attack really do?" or "can this Pokémon retreat?".
"""

from typing import Dict, List, Optional

from engine.cards import CARDS

TYPES = ("Grass", "Fire", "Water", "Lightning", "Psychic", "Fighting", "Darkness", "Metal", "Dragon", "Colorless")


# =============================================================================
# Generic board helpers
# =============================================================================
def all_slots(p) -> list:
    return ([p.active] if p.active else []) + list(p.bench)


def slot_key(p, sl) -> Optional[str]:
    if p.active is sl:
        return "active"
    for i, b in enumerate(p.bench):
        if b is sl:
            return f"bench:{i}"
    return None


def owner_pid(game, sl) -> Optional[int]:
    for pid, p in enumerate(game.players):
        if p.active is sl or any(b is sl for b in p.bench):
            return pid
    return None


def is_on_bench(game, sl) -> bool:
    pid = owner_pid(game, sl)
    return pid is not None and game.players[pid].active is not sl


def is_rulebox(cd: dict) -> bool:
    return bool(cd.get("is_ex") or cd.get("is_mega") or int(cd.get("prize_value", 1) or 1) > 1)


def is_evolution(cd: dict) -> bool:
    return cd.get("stage") in ("stage1", "stage2")


def name_has(cd: dict, text: str) -> bool:
    return text.lower() in (cd.get("en_name") or "").lower()


def card_has_ability(cd: dict) -> bool:
    return bool(cd.get("abilities"))


def pokemon_types(game, sl) -> List[str]:
    cd = sl.card_def
    types = [cd.get("type") or "Colorless"]
    raw = raw_ability_names(sl)
    if "Double Type" in raw and abilities_active(game, sl):
        for t in ("Grass", "Fire"):
            if t not in types:
                types.append(t)
    if "Dual Core" in raw and abilities_active(game, sl) and tool_name(game, sl) == "Future Booster Energy Capsule":
        types = ["Fighting", "Metal"]
    return types


def is_type(game, sl, t: str) -> bool:
    return t in pokemon_types(game, sl)


def tool_name(game, sl) -> Optional[str]:
    td = sl.active_tool_def(game) if sl else None
    return td["en_name"] if td else None


def energy_names(sl) -> List[str]:
    return [CARDS[e["card_id"]]["en_name"] for e in sl.attached_energies]


def special_energy_names(sl) -> List[str]:
    return [CARDS[e["card_id"]]["en_name"] for e in sl.attached_energies if CARDS[e["card_id"]].get("subtype") == "special"]


def count_energy(game, sl, etype: Optional[str] = None) -> int:
    """Counts Energy units provided (Any counts toward a type)."""
    total = 0
    for e in sl.attached_energies:
        provs = game.effective_energy_provides(sl, e)
        if etype is None:
            total += len(provs)
        else:
            total += sum(1 for pr in provs if pr == etype or pr == "Any")
    return total


def count_energy_cards(sl, pred=None) -> int:
    return sum(1 for e in sl.attached_energies if pred is None or pred(CARDS[e["card_id"]]))


def has_energy_type(game, sl, etype: str) -> bool:
    return count_energy(game, sl, etype) > 0


def is_basic_energy(cd: dict) -> bool:
    return cd.get("category") == "energy" and cd.get("subtype") == "basic"


def basic_energy_of(cd: dict, etype: Optional[str]) -> bool:
    return is_basic_energy(cd) and (etype is None or cd.get("energy_type") == etype)


# =============================================================================
# Ability presence & ability-negation (Watchtower, Pyroduct, Initialization, ...)
# =============================================================================
def raw_ability_names(sl) -> List[str]:
    if sl is None:
        return []
    return [a.get("en_name", "") for a in (sl.card_def.get("abilities") or [])]


def _stadium(game) -> Optional[str]:
    return game.active_stadium_en_name()


def abilities_active(game, sl) -> bool:
    """False when an effect in play removes this Pokémon's Abilities."""
    if sl is None or sl.is_fossil_body:
        return False
    cd = sl.card_def
    st = _stadium(game)
    if st == "Team Rocket's Watchtower" and cd.get("type") == "Colorless":
        return False
    if st == "Legendary Pyroduct" and is_evolution(cd):
        return False
    me = owner_pid(game, sl)
    for pid, pl in enumerate(game.players):
        act = pl.active
        if act is None or act.is_fossil_body:
            continue
        a_names = raw_ability_names(act)
        # Iron Thorns ex - Initialization (Rule Box Pokémon lose Abilities except Future)
        if "Initialization" in a_names and is_rulebox(cd) and not cd.get("is_future"):
            return False
        # Flutter Mane - Midnight Fluttering (opponent's Active has no Abilities)
        if "Midnight Fluttering" in a_names and me is not None and pid != me and game.players[me].active is sl:
            if "Midnight Fluttering" not in raw_ability_names(sl):
                return False
    # Gastrodon - Sticky Bind (Benched Stage 2 lose Abilities)
    if cd.get("stage") == "stage2" and me is not None and game.players[me].active is not sl:
        for pl in game.players:
            if any("Sticky Bind" in raw_ability_names(b) for b in pl.bench):
                return False
    return True


def has_ability(game, sl, name: str) -> bool:
    return sl is not None and name in raw_ability_names(sl) and abilities_active(game, sl)


def slots_with_ability(game, pid: int, name: str, where: str = "any") -> list:
    p = game.players[pid]
    pool = all_slots(p)
    if where == "active":
        pool = [p.active] if p.active else []
    elif where == "bench":
        pool = list(p.bench)
    return [s for s in pool if has_ability(game, s, name)]


def player_has_ability(game, pid: int, name: str, where: str = "any") -> bool:
    return bool(slots_with_ability(game, pid, name, where))


# =============================================================================
# Timed effects (slot-level and player-level)
# =============================================================================
def add_slot_effect(game, sl, kind: str, from_turn: int, until_turn: int, **data) -> None:
    sl.effects.append({"kind": kind, "from": from_turn, "until": until_turn, **data})


def slot_effects(game, sl, kind: str) -> List[dict]:
    t = game.turn_number
    return [e for e in getattr(sl, "effects", []) if e["kind"] == kind and e["from"] <= t <= e["until"]]


def add_player_effect(game, pid: int, kind: str, from_turn: int, until_turn: int, **data) -> None:
    game.player_effects[pid].append({"kind": kind, "from": from_turn, "until": until_turn, **data})


def player_effects(game, pid: int, kind: str) -> List[dict]:
    t = game.turn_number
    return [e for e in game.player_effects[pid] if e["kind"] == kind and e["from"] <= t <= e["until"]]


def prune_effects(game) -> None:
    t = game.turn_number
    for pid in (0, 1):
        game.player_effects[pid] = [e for e in game.player_effects[pid] if e["until"] >= t]
        for sl in all_slots(game.players[pid]):
            sl.effects = [e for e in sl.effects if e["until"] >= t]


# =============================================================================
# Protection from attack *effects* (Mist / Rocky Energy, Hide 'n' Sneak, Unaware, ...)
# =============================================================================
def attack_effects_blocked(game, attacker_pid: int, target) -> bool:
    if target is None:
        return False
    tp = owner_pid(game, target)
    if tp is None or tp == attacker_pid:
        return False
    en = energy_names(target)
    if "Mist Energy" in en:
        return True
    if "Rocky Fighting Energy" in en and is_type(game, target, "Fighting"):
        return True
    for ab in ("Emperor's Stance", "Unaware", "Hide 'n' Sneak"):
        if has_ability(game, target, ab):
            return True
    if has_ability(game, target, "Mighty Shell"):
        atk = game.players[attacker_pid].active
        if atk and special_energy_names(atk):
            return True
    if has_ability(game, target, "Sparkling Scales"):
        atk = game.players[attacker_pid].active
        if atk and atk.card_def.get("is_tera"):
            return True
    if target.card_def.get("stage") == "basic" and target.card_def.get("owner") == "Team Rocket":
        if player_has_ability(game, tp, "Repelling Veil"):
            return True
    on_bench = game.players[tp].active is not target
    if on_bench:
        if player_has_ability(game, tp, "Spherical Shield"):
            return True
        for ab in ("Keep Hidden", "So Submerged", "Storehouse Hideaway"):
            if has_ability(game, target, ab):
                return True
    for eff in slot_effects(game, target, "prevent"):
        if eff.get("effects") and _prevent_matches(game, eff, game.players[attacker_pid].active, 0):
            return True
    return False


def ability_effects_blocked(game, source_pid: int, target) -> bool:
    tp = owner_pid(game, target)
    if tp is None or tp == source_pid:
        return False
    return has_ability(game, target, "Luminous Wing") or has_ability(game, target, "Hide 'n' Sneak")


def trainer_effects_blocked(game, user_pid: int, target, subtype: str) -> bool:
    """Wide Wall / Snow Camouflage / Unnerve protect from the opponent's Item/Supporter effects."""
    tp = owner_pid(game, target)
    if tp is None or tp == user_pid:
        return False
    if subtype in ("item", "supporter") and (has_ability(game, target, "Snow Camouflage") or has_ability(game, target, "Unnerve")):
        return True
    if subtype == "supporter":
        act = game.players[tp].active
        if act and has_ability(game, act, "Wide Wall"):
            return True
    return False


# =============================================================================
# HP
# =============================================================================
def hp_bonus(game, sl, owner: int) -> int:
    cd = sl.card_def
    bonus = 0
    if abilities_active(game, sl):
        names = raw_ability_names(sl)
        if "Scale Up" in names and count_energy(game, sl, "Grass") >= 6:
            bonus += 250
        if "Adrena-Power" in names and has_energy_type(game, sl, "Darkness"):
            bonus += 100
        if "Tyrannically Gutsy" in names and special_energy_names(sl):
            bonus += 150
        if "Craftsmanship" in names:
            bonus += 40 * count_energy(game, sl, "Fighting")
        if "Resilient Soul" in names and owner is not None:
            bonus += 50 * game.players[1 - owner].prizes_taken
    if owner is not None and player_has_ability(game, owner, "Vibrant Dance"):
        bonus += 40
    if "Growing Grass Energy" in energy_names(sl) and cd.get("type") == "Grass":
        bonus += 20 * energy_names(sl).count("Growing Grass Energy")
    if _stadium(game) == "Ange Floette" and name_has(cd, "Mega Floette ex"):
        bonus += 150
    return bonus


# =============================================================================
# Retreat
# =============================================================================
def retreat_cost_override(game, sl, owner: int, rc: int) -> int:
    """Applies retreat-cost Abilities / Energy / Stadium / lingering effects. Returns new cost (>=0)."""
    cd = sl.card_def
    p = game.players[owner] if owner is not None else None
    is_active = p is not None and p.active is sl
    names = raw_ability_names(sl) if abilities_active(game, sl) else []
    if "Agile" in names or "Melt Away" in names:
        if not sl.attached_energies:
            return 0
    if "Punk Out" in names and owner is not None:
        if any(s.card_def.get("is_ex") for s in all_slots(game.players[1 - owner])):
            return 0
    if "Magnetic Metal Energy" in energy_names(sl) and cd.get("type") == "Metal":
        return 0
    if owner is not None:
        if has_energy_type(game, sl, "Metal") and player_has_ability(game, owner, "Metal Bridge"):
            return 0
        if cd.get("stage") == "basic" and (player_has_ability(game, owner, "Cottony Carrier") or player_has_ability(game, owner, "Skyliner")):
            return 0
        if is_active:
            for ab in ("Nighttime Byway", "Secret Forest Path"):
                rc -= 2 * len(slots_with_ability(game, owner, ab, "bench"))
            opp = 1 - owner
            if is_evolution(cd) and player_has_ability(game, opp, "Big Net"):
                rc += 1
            if player_has_ability(game, opp, "Binding Flame"):
                rc += 1
    if _stadium(game) == "Paradise Resort" and cd.get("en_name") == "Psyduck":
        rc -= 1
    for eff in slot_effects(game, sl, "cost_more"):
        rc += int(eff.get("retreat", 0))
    return max(0, rc)


def retreat_blocked_reason(game, pid: int, sl) -> Optional[str]:
    if slot_effects(game, sl, "cant_retreat"):
        return "기술 효과로 이번 차례에는 후퇴할 수 없습니다."
    if "poisoned" in sl.statuses and player_effects(game, pid, "poison_cant_retreat"):
        return "[보미카의 라이브] 효과로 독 상태인 포켓몬은 후퇴할 수 없습니다."
    return None


# =============================================================================
# Attack cost & attack legality
# =============================================================================
def adjust_attack_cost(game, pid: int, sl, atk: dict, cost: List[str]) -> List[str]:
    cd = sl.card_def
    p = game.players[pid]
    opp = game.players[1 - pid]
    text = (atk.get("en_text") or "").lower()
    names = raw_ability_names(sl) if abilities_active(game, sl) else []

    def drop_colorless(n):
        for _ in range(max(0, n)):
            if "Colorless" in cost:
                cost.remove("Colorless")

    if "Food Prep" in names:
        drop_colorless(sum(1 for c in p.discard if CARDS[c["card_id"]]["en_name"] == "Kofu"))
    if "Hustle Play" in names:
        drop_colorless(len(opp.bench))
    if "Seasoned Skill" in names and atk.get("en_name") == "Blood Moon":
        pass  # handled by the Blood Moon rule in the core engine
    if "Incarnate Solidarity" in names:
        need = {"Tornadus", "Thundurus", "Landorus", "Enamorus"}
        have = {s.card_def.get("en_name") for s in all_slots(p)}
        if need.issubset(have):
            cost = [c for c in cost if c != "Colorless"]
    if "Sniper's Eye" in names and len(opp.hand) == 4:
        cost = [c for c in cost if c != "Colorless"]
    if "Tuning Echo" in names and atk.get("en_name") == "Frightening Howl" and len(p.hand) == len(opp.hand):
        cost = []
    if "Glistening Bubbles" in names and atk.get("en_name") == "Double-Edge":
        if any(s.card_def.get("is_tera") for s in all_slots(p)):
            cost = ["Psychic"]
    if "Plasma Bane" in names and atk.get("en_name") == "Trifrost":
        if any("Colress" in CARDS[c["card_id"]]["en_name"] for c in opp.discard):
            cost = ["Colorless"]
    # Attack text: "If this Pokémon has any damage counters on it, this attack can be used for X."
    import re
    m = re.search(r"if this pokémon has any damage counters on it, this attack can be used for (\w+)", text)
    if m and sl.damage > 0:
        cost = [m.group(1).capitalize()]
    if "if this pokémon is affected by a special condition, ignore all energy in this attack's cost" in text and sl.statuses:
        cost = []
    for eff in slot_effects(game, sl, "cost_more"):
        cost = cost + ["Colorless"] * int(eff.get("attack", 0))
    return cost


def attack_blocked_reason(game, pid: int, sl, atk: dict) -> Optional[str]:
    p = game.players[pid]
    opp = game.players[1 - pid]
    names = raw_ability_names(sl) if abilities_active(game, sl) else []
    text = (atk.get("en_text") or "").lower()
    if "Born to Slack" in names and not any(s.card_def.get("is_ex") for s in all_slots(opp)):
        return "[게으름 체질]: 상대 필드에 포켓몬 ex가 없어 기술을 사용할 수 없습니다."
    if "Power Saver" in names and sum(1 for s in all_slots(p) if s.card_def.get("owner") == "Team Rocket") < 4:
        return "[파워 세이버]: 로켓단의 포켓몬이 4마리 이상 있어야 기술을 사용할 수 있습니다."
    if "Restricted Activation" in names and len(p.hand) < 10:
        return "[제한 기동]: 패가 10장 이상이어야 기술을 사용할 수 있습니다."
    for eff in slot_effects(game, sl, "cant_attack"):
        return "기술 효과로 이번 차례에는 공격할 수 없습니다."
    if player_effects(game, pid, "no_attack"):
        return "기술 효과로 이번 차례에는 내 포켓몬이 공격할 수 없습니다."
    for eff in player_effects(game, pid, "low_energy_cant_attack"):
        if len(sl.attached_energies) <= int(eff.get("n", 1)):
            return "상대 기술 효과로 에너지가 적은 포켓몬은 공격할 수 없습니다."
    for eff in slot_effects(game, sl, "disabled_attack"):
        if eff.get("name") == atk.get("en_name"):
            return f"상대 기술 효과로 [{atk.get('name')}]을(를) 사용할 수 없습니다."
    if "you can use this attack only if you go second, and only during your first turn" in text:
        if not (game.first_player != pid and game.turn_number == 2):
            return "이 기술은 후공의 첫 번째 차례에만 사용할 수 있습니다."
    if "if you go second, you can't use this attack during your first turn" in text:
        if game.first_player != pid and game.turn_number == 2:
            return "후공의 첫 번째 차례에는 이 기술을 사용할 수 없습니다."
    import re
    m = re.search(r"you can use this attack only if this pokémon used (.+?) during your last turn", text)
    if m and not (sl.last_attack_turn == game.turn_number - 2 and (sl.last_attack_name or "").lower() == m.group(1).strip()):
        return f"직전 내 차례에 [{m.group(1)}]을(를) 사용했어야 합니다."
    m = re.search(r"if 1 of your pokémon used (.+?) during your last turn, this attack can't be used", text)
    if m:
        used = game.attack_history.get(pid, {}).get(game.turn_number - 2)
        if used and used.lower() == m.group(1).strip():
            return f"직전 내 차례에 [{m.group(1)}]을(를) 사용해서 이번 차례에는 사용할 수 없습니다."
    return None


def can_attack_first_turn(game, pid: int, sl, atk: dict) -> bool:
    text = (atk.get("en_text") or "").lower()
    if "if you go first, you can use this attack during your first turn" in text:
        return True
    if has_ability(game, sl, "Debut Performance"):
        return True
    return False


# =============================================================================
# Damage modifiers
# =============================================================================
def attacker_bonus(game, pid: int, attacker, defender, atk: dict, notes: List[str]) -> int:
    """'Do N more damage to your opponent's Active Pokémon (before applying Weakness and Resistance)'."""
    p = game.players[pid]
    opp = game.players[1 - pid]
    cd = attacker.card_def
    dcd = defender.card_def
    bonus = game.pluspower_bonus
    for t in pokemon_types(game, attacker):
        if game.type_damage_boost.get(t):
            bonus += game.type_damage_boost[t]
            break
    if dcd.get("is_ex"):
        bonus += game.ex_damage_boost

    tn = tool_name(game, attacker)
    if tn == "Maximum Belt" and dcd.get("is_ex"):
        bonus += 50
        notes.append("맥시멈벨트 +50")
    elif tn == "Brave Bangle" and dcd.get("is_ex") and not is_rulebox(cd):
        bonus += 30
        notes.append("브레이브 뱅글 +30")
    elif tn == "Future Booster Energy Capsule" and cd.get("is_future"):
        bonus += 20
    elif tn == "Binding Mochi" and "poisoned" in attacker.statuses:
        bonus += 40
    elif tn == "Hop's Choice Band" and cd.get("owner") == "Hop":
        bonus += 30
    elif tn == "Light Ball" and cd.get("en_name") == "Pikachu ex" and dcd.get("is_ex"):
        bonus += 50
        notes.append("전기구슬 +50")

    if is_type(game, attacker, "Lightning"):
        bonus += 20 * energy_names(attacker).count("Voltaic Lightning Energy")
    if _stadium(game) == "Postwick" and cd.get("owner") == "Hop":
        bonus += 30

    names = raw_ability_names(attacker) if abilities_active(game, attacker) else []
    if "Supreme Overlord" in names:
        bonus += 30 * opp.prizes_taken
    if "Compound Eyes" in names and card_has_ability(dcd):
        bonus += 50
    if "Lose Cool" in names and attacker.damage >= 20:
        bonus += 120
    if "Adrena-Power" in names and has_energy_type(game, attacker, "Darkness"):
        bonus += 100
    if "Excited Power" in names and any(s.card_def.get("is_mega") and s.card_def.get("type") == "Darkness" for s in all_slots(p)):
        bonus += 120
    if "Synchro Pulse" in names and len(p.hand) == len(opp.hand):
        bonus += 80
    if getattr(attacker, "torrential_heart_turn", -1) == game.turn_number:
        bonus += 120

    # Team-wide support Abilities
    def team_count(name):
        return len(slots_with_ability(game, pid, name))

    if cd.get("owner") == "Cynthia":
        bonus += 30 * team_count("Cheer On to Glory")
    if is_type(game, attacker, "Fire") and is_evolution(cd):
        bonus += 10 * team_count("Victory Cheer")
    if is_type(game, attacker, "Fighting"):
        bonus += 30 * team_count("Powerful a-Salt")
    if cd.get("is_future") and cd.get("en_name") != "Iron Crown ex":
        bonus += 20 * team_count("Cobalt Command")
    if is_type(game, attacker, "Grass") or is_type(game, attacker, "Fire"):
        bonus += 20 * team_count("Sunny Day")
    if cd.get("owner") == "Hop" and team_count("Extra Helpings"):
        bonus += 30
    bonus += 20 * team_count("Regal Cheer")
    if is_evolution(dcd):
        bonus += 30 * team_count("Primal Knowledge")

    for eff in slot_effects(game, attacker, "next_atk_boost"):
        if not eff.get("attack") or eff["attack"] == atk.get("en_name"):
            bonus += int(eff.get("amount", 0))
    for eff in player_effects(game, pid, "atk_boost"):
        if eff.get("non_rulebox") and is_rulebox(cd):
            continue
        bonus += int(eff.get("amount", 0))
    return bonus


def attacker_penalty(game, pid: int, attacker, defender) -> int:
    """'Attacks used by ... do N less damage (before applying Weakness and Resistance)'."""
    opp = 1 - pid
    pen = 0
    dp = game.players[opp]
    if dp.active is defender:
        if has_ability(game, defender, "Lonely Gaze"):
            pen += 20
        if has_ability(game, defender, "Intimidating Fang"):
            pen += 30
    if attacker.attached_tool and attacker.active_tool_def(game) and player_has_ability(game, opp, "Gloomy Garbage"):
        pen += 20
    for eff in slot_effects(game, attacker, "atk_minus"):
        pen += int(eff.get("amount", 0))
    return pen


def weakness_of(game, defender, attacker_pid: int) -> Optional[str]:
    for eff in slot_effects(game, defender, "no_weakness"):
        return None
    for eff in slot_effects(game, defender, "weakness_override"):
        return eff.get("type")
    dpid = 1 - attacker_pid
    if defender.card_def.get("type") == "Dragon" and player_has_ability(game, attacker_pid, "Fairy Zone"):
        return "Psychic"
    return defender.card_def.get("weakness")


def weakness_multiplier(game, attacker_pid: int) -> int:
    for pid in (0, 1):
        if player_has_ability(game, pid, "Supereffective Pheromones"):
            if any(s.card_def.get("en_name") == "Volbeat" for s in all_slots(game.players[pid])):
                return 3
    return 2


def _prevent_matches(game, eff: dict, attacker, dmg: int) -> bool:
    cond = eff.get("cond", "all")
    if attacker is None:
        return cond == "all"
    acd = attacker.card_def
    if cond == "all":
        return True
    if cond.startswith("le:"):
        return dmg <= int(cond.split(":")[1])
    if cond == "from_basic":
        return acd.get("stage") == "basic"
    if cond.startswith("from_basic_non:"):
        return acd.get("stage") == "basic" and acd.get("type") != cond.split(":")[1]
    if cond == "from_ex":
        return bool(acd.get("is_ex"))
    if cond == "from_evolution":
        return is_evolution(acd)
    if cond == "from_ability":
        return card_has_ability(acd)
    if cond == "from_burned":
        return "burned" in attacker.statuses
    if cond == "from_ancient":
        return bool(acd.get("is_ancient"))
    return False


def defender_reduction(game, attacker_pid: int, attacker, defender, notes: List[str]) -> int:
    """'Takes N less damage (after applying Weakness and Resistance)'. Returns net reduction (negative = more)."""
    dpid = owner_pid(game, defender)
    dcd = defender.card_def
    acd = attacker.card_def if attacker else {}
    red = 0
    st = _stadium(game)
    red += getattr(defender, "damage_reduction_next_turn", 0) if dpid is not None and game.players[dpid].active is defender else 0
    for eff in slot_effects(game, defender, "take_less"):
        if eff.get("cond") == "from_evolution" and not is_evolution(acd):
            continue
        red += int(eff.get("amount", 0))
    for eff in slot_effects(game, defender, "take_more"):
        red -= int(eff.get("amount", 0))
    if st == "Full Metal Lab" and is_type(game, defender, "Metal"):
        red += 30
    if st == "Granite Cave" and dcd.get("owner") == "Steven":
        red += 30
    if dpid is not None:
        for eff in player_effects(game, dpid, "team_take_less"):
            if eff.get("type") and not is_type(game, defender, eff["type"]):
                continue
            red += int(eff.get("amount", 0))
        if dcd.get("stage") == "basic" and dcd.get("type") == "Colorless":
            bouff = [s for s in all_slots(game.players[dpid]) if s.card_def.get("en_name", "").startswith("Bouffalant")]
            if len(bouff) >= 2 and any(has_ability(game, s, "Curly Wall") for s in bouff):
                red += 60
                notes.append("컬리월 -60")
        red += 10 * len(slots_with_ability(game, dpid, "Protective Bell"))
        if has_energy_type(game, defender, "Metal"):
            red += 20 * len(slots_with_ability(game, dpid, "Gear Coating"))
        if has_energy_type(game, defender, "Water") and player_has_ability(game, dpid, "Tundra Wall"):
            red += 50
        if dcd.get("owner") == "Steven" and slots_with_ability(game, dpid, "Stone Palace", "bench"):
            red += 30
    names = raw_ability_names(defender) if abilities_active(game, defender) else []
    if "Rock Armor" in names and defender.attached_energies:
        red += 30
    if "High Density Armor" in names and defender.damage == 0:
        red += 60
    for ab in ("Exoskeleton", "Solid Shell", "Fur Coat"):
        if ab in names:
            red += 20
    for ab in ("Diamond Coat", "Bouffer", "Mud Coat", "Thicket Body", "Soft Wool", "Solid Body"):
        if ab in names:
            red += 30
    if "Thick Fat" in names and attacker and (is_type(game, attacker, "Fire") or is_type(game, attacker, "Water")):
        red += 30
    tn = tool_name(game, defender)
    if attacker:
        if tn == "Thick Scale" and is_type(game, defender, "Dragon") and any(is_type(game, attacker, t) for t in ("Grass", "Fire", "Water", "Lightning")):
            red += 50
            notes.append("두꺼운비늘 -50")
        elif tn == "Custom Vest" and acd.get("is_mega") and not dcd.get("is_mega"):
            red += 60
            notes.append("특별주문조끼 -60")
        elif tn == "Sacred Charm" and card_has_ability(acd):
            red += 30
            notes.append("성스러운 부적 -30")
    return red


def damage_prevented(game, attacker_pid: int, attacker, defender, dmg: int, notes: List[str]) -> bool:
    dpid = owner_pid(game, defender)
    acd = attacker.card_def if attacker else {}
    on_bench = dpid is not None and game.players[dpid].active is not defender
    for eff in slot_effects(game, defender, "prevent"):
        if _prevent_matches(game, eff, attacker, dmg):
            notes.append("데미지 방지 효과!")
            return True
    names = raw_ability_names(defender) if abilities_active(game, defender) else []
    if attacker:
        if "Armor Tail" in names and acd.get("stage") == "basic" and acd.get("is_ex"):
            notes.append("테일아머로 데미지 무효")
            return True
        if ("Mysterious Rock Inn" in names or "Safeguard" in names) and acd.get("is_ex"):
            notes.append("포켓몬 ex 데미지 무효")
            return True
        if "Mighty Shell" in names and special_energy_names(attacker):
            return True
        if "Sparkling Scales" in names and acd.get("is_tera"):
            return True
        if "Cornerstone Stance" in names and card_has_ability(acd):
            notes.append("주춧돌의 자세로 데미지 무효")
            return True
        if dpid is not None and len(attacker.attached_energies) <= 2 and slots_with_ability(game, dpid, "Ancient Bulwark", "bench"):
            notes.append("고대의 방벽 데미지 무효")
            return True
    if "Impervious Shell" in names and dmg >= 200:
        notes.append("견고한 껍질 데미지 무효")
        return True
    if on_bench:
        if defender.card_def.get("is_tera"):
            return True
        if "Shadowy Darkness Energy" in energy_names(defender) and is_type(game, defender, "Darkness"):
            return True
        if dpid is not None:
            if not is_rulebox(defender.card_def) and player_has_ability(game, dpid, "Flower Curtain"):
                return True
            if player_has_ability(game, dpid, "Spherical Shield"):
                return True
        for ab in ("Keep Hidden", "So Submerged", "Storehouse Hideaway"):
            if ab in names:
                return True
    # Coin-flip prevention
    if dmg > 0 and ("Smooth Coat" in names or "Expert Hider" in names or ("Adrena-Pheromone" in names and has_energy_type(game, defender, "Darkness"))):
        if game._flip_coin():
            notes.append("동전 앞면! 데미지 방지")
            return True
    return False


def apply_survival(game, defender, dpid: int, was_full_hp: bool, notes: List[str]) -> None:
    """Survival Brace / Sturdy / Resolute Heart / Tenacious Body / Durable Body."""
    if defender.current_hp(game, dpid) > 0:
        return
    names = raw_ability_names(defender) if abilities_active(game, defender) else []
    if was_full_hp and ("Sturdy" in names or "Resolute Heart" in names):
        defender.damage = defender.effective_max_hp(game, dpid) - 10
        notes.append("특성으로 HP 10 남기고 버팀!")
        return
    td = defender.active_tool_def(game)
    if was_full_hp and td and td["en_name"] == "Survival Brace":
        defender.damage = defender.effective_max_hp(game, dpid) - 10
        game.players[dpid].discard.append(defender.attached_tool)
        defender.attached_tool = None
        notes.append("서바이브 깁스 발동(HP 10 생존)!")
        return
    if "Tenacious Body" in names or "Durable Body" in names:
        if game._flip_coin():
            defender.damage = defender.effective_max_hp(game, dpid) - 10
            notes.append("동전 앞면! HP 10으로 버팀")


# =============================================================================
# Damage counters (effects of attacks / Abilities)
# =============================================================================
def place_counters(game, source_pid: int, target, amount: int, source: str = "attack") -> int:
    """Places damage counters (amount in HP). Respects Battle Cage & effect protections."""
    if target is None or amount <= 0:
        return 0
    tp = owner_pid(game, target)
    if tp is not None and tp != source_pid:
        on_bench = game.players[tp].active is not target
        if on_bench and _stadium(game) == "Battle Cage":
            return 0
        if source == "attack" and attack_effects_blocked(game, source_pid, target):
            return 0
        if source == "ability" and ability_effects_blocked(game, source_pid, target):
            return 0
    target.damage += amount
    return amount


def heal_slot(game, pid: int, sl, amount: Optional[int]) -> int:
    """Heals damage (None = all). Respects Life-Locked and Legendary Trench."""
    if sl is None or sl.damage <= 0:
        return 0
    p = game.players[pid]
    if p.active is sl and player_has_ability(game, 1 - pid, "Life-Locked"):
        return 0
    if amount is None:
        healed = sl.damage
    else:
        if _stadium(game) == "Legendary Trench":
            amount *= 2
        healed = min(sl.damage, amount)
    sl.damage -= healed
    if healed > 0:
        sl.healed_turn = game.turn_number
    return healed


# =============================================================================
# Bench / non-active attack damage
# =============================================================================
def damage_by_attack(game, attacker_pid: int, attacker, target, amount: int, notes: Optional[List[str]] = None,
                     apply_wr: bool = False, ignore_effects: bool = False) -> int:
    """Deals attack damage to a Pokémon other than via the main Active damage pipeline."""
    if target is None or amount <= 0:
        return 0
    notes = notes if notes is not None else []
    tp = owner_pid(game, target)
    dmg = amount
    if apply_wr and attacker is not None:
        weak = weakness_of(game, target, attacker_pid)
        if weak and weak in pokemon_types(game, attacker):
            dmg *= weakness_multiplier(game, attacker_pid)
        if target.card_def.get("resistance") in pokemon_types(game, attacker):
            dmg = max(0, dmg - 30)
    on_bench = tp is not None and game.players[tp].active is not target
    if on_bench and target.card_def.get("is_tera"):
        return 0
    if tp is not None and tp != attacker_pid:
        if not ignore_effects:
            if damage_prevented(game, attacker_pid, attacker, target, dmg, notes):
                return 0
            dmg -= defender_reduction(game, attacker_pid, attacker, target, notes)
    dmg = max(0, dmg)
    was_full = target.damage == 0
    target.damage += dmg
    if tp is not None and tp != attacker_pid:
        apply_survival(game, target, tp, was_full, notes)
    return dmg


# =============================================================================
# Reactions when the Active Pokémon is damaged by an attack
# =============================================================================
def on_active_damaged(game, attacker_pid: int, attacker, defender, final_dmg: int, notes: List[str]) -> None:
    if final_dmg <= 0 or attacker is None:
        return
    dpid = 1 - attacker_pid
    dp = game.players[dpid]
    ap = game.players[attacker_pid]
    dcd = defender.card_def
    td = defender.active_tool_def(game)
    tn = td["en_name"] if td else None
    if tn == "Lucky Helmet":
        game._draw_cards(dpid, 2)
        notes.append("럭키멧 2드로우")
    elif tn == "Punk Helmet" and is_type(game, defender, "Darkness"):
        attacker.damage += 40
        notes.append("펑크멧 반격 40")
    elif tn == "Deluxe Bomb":
        attacker.damage += 120
        dp.discard.append(defender.attached_tool)
        defender.attached_tool = None
        notes.append("디럭스봄 반격 120!")
    elif tn == "Adversity Policy" and weakness_of(game, defender, attacker_pid) in pokemon_types(game, attacker):
        game._draw_cards(dpid, 3)
        notes.append("역경보험 3드로우")
    elif tn == "Handheld Fan" and attacker.attached_energies and ap.bench:
        ec = attacker.attached_energies.pop(0)
        ap.bench[0].attached_energies.append(ec)
        notes.append("핸디 서큘레이터: 공격 포켓몬 에너지 이동")
    elif tn == "Team Rocket's Hypnotizer" and dcd.get("owner") == "Team Rocket":
        attacker.try_apply_status(game, attacker_pid, "asleep")
        notes.append("로켓단의 최면장치: 공격 포켓몬 잠듦")
    elif tn == "Tremendous Bomb" and not dcd.get("is_mega") and attacker.card_def.get("is_mega") and final_dmg >= 240:
        attacker.damage += 120
        dp.discard.append(defender.attached_tool)
        defender.attached_tool = None
        notes.append("대폭발 폭탄 반격 120!")
    spiky = energy_names(defender).count("Spiky Energy")
    if spiky:
        attacker.damage += 20 * spiky
        notes.append("스파이크 에너지 반격")

    names = raw_ability_names(defender) if abilities_active(game, defender) else []
    if "Pummeling Payback" in names:
        attacker.damage += 20 * count_energy(game, defender, "Metal")
    if "Shell Spikes" in names and attacker.attached_energies:
        ap.discard.append(attacker.attached_energies.pop(0))
        notes.append("셸스파이크: 공격 포켓몬 에너지 트래쉬")
    if "Needly Armor" in names:
        attacker.damage += 30 * count_energy(game, defender, "Grass")
    for ab, amt in (("Counterattack Quills", 30), ("Counterattacking Crest", 50), ("Automated Combat", 30), ("Counterattack", 30)):
        if ab in names:
            attacker.damage += amt
            notes.append(f"반격 {amt}")
    if "Incandescent Body" in names:
        attacker.try_apply_status(game, attacker_pid, "burned")
    if "Poison Point" in names:
        attacker.try_apply_status(game, attacker_pid, "poisoned")
    if "Smog Signals" in names:
        game.queue_bench_search(dpid, lambda cd: name_has(cd, "Koffing"), 2, "💨 스모그 시그널: 벤치로 내보낼 '또가스' 포켓몬")
    if is_type(game, defender, "Darkness"):
        attacker.damage += 10 * len(slots_with_ability(game, dpid, "Spiteful Swirl"))
    if dcd.get("en_name", "").startswith("Wishiwashi") and player_has_ability(game, dpid, "Counterattack Grouping"):
        attacker.damage += 30
    for eff in slot_effects(game, defender, "retaliate"):
        amt = final_dmg if eff.get("mirror") else int(eff.get("amount", 0))
        attacker.damage += amt
        notes.append(f"반격 {amt}")


# =============================================================================
# Knock Outs (Prize modifiers & on-KO effects)
# =============================================================================
def ko_prize_value(game, victim_pid: int, sl, is_active: bool, base: int) -> int:
    ctx = game.current_attack
    by_attack = bool(ctx) and ctx.get("pid") == 1 - victim_pid
    attacker = ctx.get("attacker") if by_attack else None
    acd = attacker.card_def if attacker else {}
    val = base
    if by_attack:
        st = _stadium(game)
        if st == "Legendary Summit" and is_type(game, sl, "Colorless"):
            val -= 1
        if acd.get("is_ex"):
            if has_ability(game, sl, "Fragile Husk"):
                return 0
            if is_type(game, sl, "Darkness") and player_has_ability(game, victim_pid, "Shadowy Concealment"):
                val -= 1
        if has_ability(game, sl, "Oh No You Don't") and any(s.card_def.get("en_name") == "Pecharunt ex" for s in all_slots(game.players[victim_pid])):
            val -= 1
        if attacker and has_ability(game, attacker, "Greedy Eater") and sl.card_def.get("stage") == "basic":
            val += 1
        if is_active:
            val += int(ctx.get("extra_prizes", 0))
            for eff in slot_effects(game, sl, "ko_bonus_prize"):
                val += int(eff.get("amount", 0))
            if game.anthea_active and attacker and acd.get("owner") == "N":
                val += 3
    if is_active and player_has_ability(game, 1 - victim_pid, "Wonder Kiss"):
        if game._flip_coin():
            val += 1
            game._log("💋 [원더키스] 동전 앞면! 프라이즈를 1장 더 가져갑니다.", "ability")
    return max(0, val)


def on_knocked_out(game, victim_pid: int, sl, is_active: bool) -> List[dict]:
    """Runs on-KO effects. Returns cards that go to the hand instead of the discard pile."""
    ctx = game.current_attack
    by_attack = bool(ctx) and ctx.get("pid") == 1 - victim_pid
    attacker = ctx.get("attacker") if by_attack else None
    victim = game.players[victim_pid]
    to_hand: List[dict] = []
    if not by_attack:
        return to_hand
    names = raw_ability_names(sl) if abilities_active(game, sl) else []
    if "Infinite Shadow" in names:
        to_hand.extend(sl.stack)
    if "Final Chain" in names and victim.deck:
        game.queue_deck_search(victim_pid, None, 1, "⛓️ 파이널 체인: 덱에서 패로 가져올 카드 1장 선택")
    if "Fainting Spell" in names and attacker and game._flip_coin():
        attacker.damage = 9999
        game._log("👻 [기절 주문] 동전 앞면! 공격한 포켓몬도 기절합니다!", "ability")
    if is_active and "Photon Cord" in names and victim.bench:
        lights = [e for e in sl.attached_energies if e["card_id"] == "energy-lightning"][:2]
        if lights:
            uids = {e["uid"] for e in lights}
            sl.attached_energies = [e for e in sl.attached_energies if e["uid"] not in uids]
            victim.bench[0].attached_energies.extend(lights)
    if is_active and "Exploding Needles" in names and attacker:
        attacker.damage += 60
    if is_active and "Sandy Flapping" in names:
        opp = game.players[1 - victim_pid]
        for _ in range(2):
            if opp.deck:
                opp.discard.append(opp.deck.pop(0))
    td = sl.active_tool_def(game)
    if td and td["en_name"] == "Amulet of Hope" and victim.deck:
        game.queue_deck_search(victim_pid, None, 3, "🍀 희망의 애뮬렛: 덱에서 패로 가져올 카드 선택")
    if is_type(game, sl, "Water") and player_has_ability(game, victim_pid, "Diver's Catch"):
        waters = [e for e in sl.attached_energies if e["card_id"] == "energy-water"]
        uids = {e["uid"] for e in waters}
        sl.attached_energies = [e for e in sl.attached_energies if e["uid"] not in uids]
        to_hand.extend(waters)
    return to_hand


# =============================================================================
# Pokémon Checkup extras
# =============================================================================
def checkup_poison_damage(game, pid: int, sl, base: int) -> int:
    for eff in slot_effects(game, sl, "poison_counters"):
        base = int(eff.get("amount", base))
    if player_has_ability(game, 1 - pid, "Toxic Subjugation", "active"):
        base += 50
    return base


def checkup_burn_damage(game, pid: int, sl, base: int) -> int:
    for eff in slot_effects(game, sl, "burn_counters"):
        base = int(eff.get("amount", base))
    base += 30 * len(slots_with_ability(game, 1 - pid, "Magma Surge"))
    return base


def checkup_extras(game) -> None:
    for pid in (0, 1):
        p = game.players[pid]
        opp = game.players[1 - pid]
        if p.active and has_ability(game, p.active, "Sand Stream"):
            for s in all_slots(opp):
                if s.card_def.get("stage") == "basic":
                    place_counters(game, pid, s, 20, "ability")
        if slots_with_ability(game, pid, "Freezing Shroud"):
            for pl in game.players:
                for s in all_slots(pl):
                    if card_has_ability(s.card_def) and not s.card_def.get("en_name", "").startswith("Froslass"):
                        place_counters(game, pid, s, 10, "ability")
        if p.active and "asleep" in p.active.statuses and has_ability(game, p.active, "Good Sleep"):
            p.active.damage = 0


# =============================================================================
# Play restrictions (Item / Tool / Stadium / Supporter / ACE SPEC locks)
# =============================================================================
def play_blocked_reason(game, pid: int, cdef: dict) -> Optional[str]:
    opp = 1 - pid
    oa = game.players[opp].active
    sub = cdef.get("subtype")
    if cdef.get("category") == "trainer":
        if sub == "item" and oa and (has_ability(game, oa, "Daunting Gaze") or has_ability(game, oa, "Oceanic Curse")):
            return "상대 배틀 포켓몬의 특성으로 아이템을 사용할 수 없습니다."
        if sub == "tool" and oa and has_ability(game, oa, "Oceanic Curse"):
            return "상대 배틀 포켓몬의 특성으로 포켓몬의 도구를 사용할 수 없습니다."
        if sub == "stadium" and oa and has_ability(game, oa, "Massive Body"):
            return "상대 배틀 포켓몬의 특성으로 스타디움을 낼 수 없습니다."
        if sub == "stadium" and player_effects(game, pid, "stadium_lock"):
            return "상대 기술 효과로 이번 차례에는 스타디움을 낼 수 없습니다."
        if sub == "supporter" and player_effects(game, pid, "supporter_lock"):
            return "상대 기술 효과로 이번 차례에는 서포터를 사용할 수 없습니다."
    if cdef.get("is_ace_spec"):
        if any(has_ability(game, s, "ACE Nullifier") and s.attached_tool for s in all_slots(game.players[opp])):
            return "상대 [ACE 무효화] 특성으로 ACE SPEC 카드를 사용할 수 없습니다."
    if cdef.get("category") == "pokemon" and oa and has_ability(game, oa, "Potent Glare"):
        if card_has_ability(cdef) and cdef.get("owner") != "Team Rocket":
            return "상대 [위압의 눈빛] 특성으로 특성을 가진 포켓몬을 낼 수 없습니다."
    return None


def evolve_allowed_early(game, pid: int, sl, evo_def: dict) -> bool:
    """Boosted Evolution / Stimulated Evolution / Fighting Roar."""
    names = raw_ability_names(sl) if abilities_active(game, sl) else []
    p = game.players[pid]
    if "Boosted Evolution" in names and p.active is sl:
        return True
    if "Stimulated Evolution" in names and any(s.card_def.get("en_name") == "Shelmet" for s in all_slots(p)):
        return True
    if "Fighting Roar" in names:
        oa = game.players[1 - pid].active
        if oa and oa.card_def.get("is_ex"):
            return True
    return False


def evolves_into(game, sl, evo_def: dict) -> bool:
    base = sl.card_def.get("en_name")
    if base == evo_def.get("evolves_from"):
        return True
    if has_ability(game, sl, "Rainbow DNA") and evo_def.get("evolves_from") == "Eevee" and evo_def.get("is_ex"):
        return True
    return False
