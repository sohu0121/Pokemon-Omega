"""
Pokémon Abilities that need dedicated code:

* ACTIVE      - "Once during your turn, you may ..." / "As often as you like during your turn ..."
* ON_BENCH    - "When you play this Pokémon from your hand onto your Bench ..."
* ON_EVOLVE   - "When you play this Pokémon from your hand to evolve 1 of your Pokémon ..."
* event hooks - switching, attaching Energy, retreating (called from TCGGame)

Passive damage / HP / retreat / prize modifiers live in engine/effect_hooks.py.
"""

from typing import Callable, Dict, Optional, Tuple

from engine.cards import CARDS
from engine import effect_hooks as H
from engine.trainer_ext import ask, ask_slot, card_options, log, pick_cards, switch_out_opponent, take, is_basic_e

Result = Tuple[bool, str]
ACTIVE: Dict[str, Callable] = {}
ON_BENCH: Dict[str, Callable] = {}
ON_EVOLVE: Dict[str, Callable] = {}


def active(*names):
    def deco(fn):
        for n in names:
            ACTIVE[n] = fn
        return fn
    return deco


def on_bench(*names):
    def deco(fn):
        for n in names:
            ON_BENCH[n] = fn
        return fn
    return deco


def on_evolve(*names):
    def deco(fn):
        for n in names:
            ON_EVOLVE[n] = fn
        return fn
    return deco


def _name_once_used(game, pid, name) -> bool:
    d = getattr(game, "ability_name_used", None)
    if d is None:
        game.ability_name_used = d = {}
    return d.get((pid, name)) == game.turn_number


def _mark_name(game, pid, name):
    d = getattr(game, "ability_name_used", None)
    if d is None:
        game.ability_name_used = d = {}
    d[(pid, name)] = game.turn_number


def used(game, slot):
    slot.ability_used_turn = game.turn_number


def own(game, pid):
    return H.all_slots(game.players[pid])


def is_active(game, pid, slot):
    return game.players[pid].active is slot


def ability_name(ab):
    return ab.get("name") or ab.get("en_name")


def execute_active(game, pid: int, source_key: str, slot, ab: dict) -> Optional[Result]:
    en = ab.get("en_name", "")
    if not H.abilities_active(game, slot):
        return False, "현재 이 포켓몬의 특성은 효과가 사라진 상태입니다."
    text = (ab.get("en_text") or "").lower()
    if "knocked out" in text and "this pokémon" in text:
        for pl in game.players:
            if any(H.has_ability(game, s, "Damp") for s in H.all_slots(pl)):
                return False, "[습기] 특성 때문에 스스로 기절하는 특성은 사용할 수 없습니다."
    fn = ACTIVE.get(en)
    if fn is None:
        return None
    return fn(game, pid, slot, ab)


# =============================================================================
# Energy acceleration
# =============================================================================
def _attach_from(game, pid, slot, ab, pile_name: str, pred, targets_fn, title, after=None, max_n=1):
    p = game.players[pid]
    pile = p.hand if pile_name == "hand" else p.discard
    cards = [c for c in pile if pred(CARDS[c["card_id"]])]
    targets = targets_fn()
    if not cards:
        return False, ("패" if pile_name == "hand" else "트래쉬") + "에 붙일 수 있는 에너지가 없습니다."
    if not targets:
        return False, "에너지를 붙일 수 있는 포켓몬이 없습니다."
    used(game, slot)
    state = {"n": 0, "res": set()}

    def pick(c):
        state["res"].add(c["uid"])

        def to(sl):
            if sl and take(pile, c):
                sl.attached_energies.append(c)
                state["n"] += 1
                log(game, f"⚡ [{ability_name(ab)}] [{sl.card_def['name']}]에게 [{CARDS[c['card_id']]['name']}] 부착!", "ability")
                if pile_name == "hand":
                    on_energy_attached(game, pid, sl, c, from_hand=True)
                if after:
                    after(sl)
        ask_slot(game, pid, pid, f"⚡ {ability_name(ab)}: 에너지를 붙일 포켓몬", targets_fn(), to,
                 ai_pick=lambda ss: p.active if p.active in ss else max(ss, key=lambda s: len(s.get_usable_attacks(game))))

    pick_cards(game, pid, f"⚡ {ability_name(ab)}: 붙일 에너지",
               lambda: [c for c in pile if pred(CARDS[c["card_id"]]) and c["uid"] not in state["res"]], max_n, pick)
    return True, ability_name(ab)


@active("Inferno Fandango")
def _inferno_fandango(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == "energy-fire", lambda: own(game, pid), "")


@active("Excited Turbo")
def _excited_turbo(game, pid, slot, ab):
    if not any(s.card_def.get("is_mega") and H.is_type(game, s, "Fire") for s in own(game, pid)):
        return False, "불꽃 메가진화 포켓몬 ex가 필드에 있어야 합니다."
    p = game.players[pid]
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == "energy-fire",
                        lambda: [b for b in p.bench if H.is_type(game, b, "Fire")], "")


@active("Electric Streamer")
def _electric_streamer(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == "energy-lightning",
                        lambda: [s for s in own(game, pid) if s.card_def.get("owner") == "Iono"], "")


@active("Seething Spirit")
def _seething(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "discard", is_basic_e, lambda: own(game, pid), "")


@active("Charging Up")
def _charging_up(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "discard", is_basic_e, lambda: [slot], "")


@active("Ripening Charge")
def _ripening(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == "energy-grass", lambda: own(game, pid), "",
                        after=lambda sl: H.heal_slot(game, pid, sl, 30))


@active("Dynamotor")
def _dynamotor(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "discard", lambda c: c["id"] == "energy-lightning", lambda: list(game.players[pid].bench), "")


@active("Generator's Touch")
def _generators_touch(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "discard", lambda c: c["id"] == "energy-lightning", lambda: own(game, pid), "")


@active("Stone Arms")
def _stone_arms(game, pid, slot, ab):
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == "energy-fighting",
                        lambda: [s for s in own(game, pid) if H.is_type(game, s, "Fighting")], "")


@active("Golden Flame")
def _golden_flame(game, pid, slot, ab):
    p = game.players[pid]
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == "energy-fire",
                        lambda: [b for b in p.bench if b.card_def.get("owner") == "Ethan"], "", max_n=2)


def _one_of_each(game, pid, slot, ab, types, targets_fn):
    """Attach 1 Basic Energy of each listed type (up to 1 of each) from the hand."""
    p = game.players[pid]
    ids = {f"energy-{t}" for t in types}
    if not any(c["card_id"] in ids for c in p.hand):
        return False, "패에 붙일 수 있는 기본 에너지가 없습니다."
    if not targets_fn():
        return False, "에너지를 붙일 수 있는 포켓몬이 없습니다."
    used(game, slot)
    done_types = set()

    def pick(c):
        def to(sl):
            if sl and take(p.hand, c):
                sl.attached_energies.append(c)
                log(game, f"⚡ [{ability_name(ab)}] [{sl.card_def['name']}]에게 [{CARDS[c['card_id']]['name']}] 부착!", "ability")
        done_types.add(c["card_id"])
        ask_slot(game, pid, pid, f"⚡ {ability_name(ab)}: 에너지를 붙일 포켓몬", targets_fn(), to,
                 ai_pick=lambda ss: p.active if p.active in ss else ss[0])

    pick_cards(game, pid, f"⚡ {ability_name(ab)}: 붙일 에너지",
               lambda: [c for c in p.hand if c["card_id"] in ids and c["card_id"] not in done_types], 2, pick)
    return True, ability_name(ab)


@active("Pyro Dance")
def _pyro_dance(game, pid, slot, ab):
    return _one_of_each(game, pid, slot, ab, ("fire", "fighting"), lambda: own(game, pid))


@active("Buddy Boost")
def _buddy_boost(game, pid, slot, ab):
    return _one_of_each(game, pid, slot, ab, ("fire", "lightning"),
                        lambda: [s for s in own(game, pid) if s.card_def["en_name"] in ("Electivire", "Magmortar")])


def _flapping(etype, need):
    def fn(game, pid, slot, ab):
        names = {s.card_def["en_name"] for s in own(game, pid)}
        if not set(need).issubset(names):
            return False, f"{' / '.join(need)}이(가) 필드에 있어야 합니다."
        return _attach_from(game, pid, slot, ab, "hand", lambda c: c["id"] == f"energy-{etype}", lambda: [slot], "")
    return fn


ACTIVE["Fiery Flapping"] = _flapping("fire", ["Articuno", "Zapdos"])
ACTIVE["Flash-Pop Flapping"] = _flapping("lightning", ["Moltres", "Articuno"])
ACTIVE["Frosty Flapping"] = _flapping("water", ["Moltres", "Zapdos"])


@active("Lethargic Charge")
def _lethargic(game, pid, slot, ab):
    p = game.players[pid]
    if is_active(game, pid, slot):
        return False, "벤치에 있을 때만 사용할 수 있습니다."
    if not p.active or p.active.card_def.get("owner") != "Larry":
        return False, "배틀 포켓몬이 청목의 포켓몬이어야 합니다."
    return _attach_from(game, pid, slot, ab, "hand", lambda c: c["category"] == "energy", lambda: [p.active], "")


@active("Overvolt Discharge")
def _overvolt(game, pid, slot, ab):
    p = game.players[pid]
    targets = [s for s in own(game, pid) if H.is_type(game, s, "Lightning")]
    es = [c for c in p.discard if is_basic_e(CARDS[c["card_id"]])][:3]
    if not targets or not es:
        return False, "번개 포켓몬 또는 트래쉬의 기본 에너지가 없습니다."
    used(game, slot)
    for i, e in enumerate(es):
        take(p.discard, e)
        t = p.active if p.active in targets else targets[i % len(targets)]
        t.attached_energies.append(e)
    slot.damage = 9999
    log(game, f"⚡ [{ability_name(ab)}] 기본 에너지 {len(es)}장을 번개 포켓몬에게 붙이고 [{slot.card_def['name']}]은(는) 기절합니다!", "ability")
    return True, ability_name(ab)


def _search_attach(game, pid, slot, ab, pred, n, targets_fn, title):
    p = game.players[pid]
    if not targets_fn():
        return False, "에너지를 붙일 포켓몬이 없습니다."
    used(game, slot)
    cards = [c for c in p.deck if pred(CARDS[c["card_id"]])][:n]
    targets = targets_fn()
    for i, c in enumerate(cards):
        take(p.deck, c)
        targets[i % len(targets)].attached_energies.append(c)
    game.rng.shuffle(p.deck)
    log(game, f"⚡ [{ability_name(ab)}] 덱에서 에너지 {len(cards)}장을 붙였습니다.", "ability")
    return True, ability_name(ab)


@active("Sunrise")
def _sunrise(game, pid, slot, ab):
    if is_active(game, pid, slot):
        return False, "벤치에 있을 때만 사용할 수 있습니다."
    return _search_attach(game, pid, slot, ab, lambda c: c["id"] == "energy-metal", 2, lambda: [slot], "")


@active("Frilled Generator")
def _frilled(game, pid, slot, ab):
    if not any(CARDS[c]["en_name"] == "Canari" for c in game.played_this_turn.get(pid, [])):
        return False, "이번 차례에 [카나리]를 사용해야 합니다."
    return _search_attach(game, pid, slot, ab, lambda c: c["id"] == "energy-lightning", 2, lambda: [slot], "")


@active("X-Boot")
def _x_boot(game, pid, slot, ab):
    p = game.players[pid]
    ps = [s for s in own(game, pid) if H.is_type(game, s, "Psychic")]
    ms = [s for s in own(game, pid) if H.is_type(game, s, "Metal")]
    if not ps and not ms:
        return False, "초/강철 포켓몬이 없습니다."
    used(game, slot)
    for et, pool in (("psychic", ps), ("metal", ms)):
        c = next((x for x in p.deck if x["card_id"] == f"energy-{et}"), None)
        if c and pool:
            take(p.deck, c)
            (p.active if p.active in pool else pool[0]).attached_energies.append(c)
    game.rng.shuffle(p.deck)
    log(game, f"⚙️ [{ability_name(ab)}] 기본 초/강철 에너지를 붙였습니다.", "ability")
    return True, ability_name(ab)


@active("Sinister Surge")
def _sinister(game, pid, slot, ab):
    p = game.players[pid]
    targets = [b for b in p.bench if H.is_type(game, b, "Darkness")]
    if not targets:
        return False, "벤치에 악 포켓몬이 없습니다."
    c = next((x for x in p.deck if x["card_id"] == "energy-darkness"), None)
    used(game, slot)
    if not c:
        game.rng.shuffle(p.deck)
        return True, "대상 없음"

    def to(sl):
        if sl and take(p.deck, c):
            sl.attached_energies.append(c)
            sl.damage += 20
            log(game, f"☠️ [{ability_name(ab)}] [{sl.card_def['name']}]에게 기본 악 에너지 부착 + 데미지 카운터 2개", "ability")
        game.rng.shuffle(p.deck)

    ask_slot(game, pid, pid, "☠️ 에너지를 붙일 벤치의 악 포켓몬", targets, to)
    return True, ability_name(ab)


def _top_attach(game, pid, slot, ab, n_top, pred, targets_fn, rest="shuffle"):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    top = p.deck[:n_top]
    es = [c for c in top if pred(CARDS[c["card_id"]])]
    targets = targets_fn()
    for i, c in enumerate(es):
        if not targets:
            break
        take(p.deck, c)
        (p.active if p.active in targets else targets[i % len(targets)]).attached_energies.append(c)
    if rest == "bottom":
        left = [c for c in top if c in p.deck]
        for c in left:
            take(p.deck, c)
        game.rng.shuffle(left)
        p.deck.extend(left)
    else:
        game.rng.shuffle(p.deck)
    log(game, f"⚡ [{ability_name(ab)}] 덱 위 {n_top}장 중 에너지 {len(es) if targets else 0}장을 붙였습니다.", "ability")
    return True, ability_name(ab)


@active("Metal Maker")
def _metal_maker(game, pid, slot, ab):
    return _top_attach(game, pid, slot, ab, 4, lambda c: c["id"] == "energy-metal", lambda: own(game, pid), rest="bottom")


@active("Beat Scales")
def _beat_scales(game, pid, slot, ab):
    return _top_attach(game, pid, slot, ab, 6, is_basic_e, lambda: [s for s in own(game, pid) if H.is_type(game, s, "Dragon")])


# =============================================================================
# Energy movement
# =============================================================================
def _move_energy(game, pid, slot, ab, src_fn, dst_fn, epred=lambda e: True, title="⚡ 에너지를 옮길 포켓몬"):
    srcs = [s for s in src_fn() if any(epred(e) for e in s.attached_energies)]
    if not srcs or not dst_fn():
        return False, "옮길 수 있는 에너지가 없습니다."
    used(game, slot)

    def from_sl(sl):
        if not sl:
            return
        e = next((x for x in sl.attached_energies if epred(x)), None)
        dsts = [d for d in dst_fn() if d is not sl]
        if not e or not dsts:
            return

        def to(dst):
            if dst and e in sl.attached_energies:
                sl.attached_energies.remove(e)
                dst.attached_energies.append(e)
                log(game, f"⚡ [{ability_name(ab)}] [{sl.card_def['name']}] → [{dst.card_def['name']}] 에너지 이동", "ability")

        ask_slot(game, pid, pid, "⚡ 에너지를 받을 포켓몬", dsts, to,
                 ai_pick=lambda ss: game.players[pid].active if game.players[pid].active in ss else ss[0])

    ask_slot(game, pid, pid, title, srcs, from_sl, ai_pick=lambda ss: max(ss, key=lambda s: len(s.attached_energies)))
    return True, ability_name(ab)


@active("Wash Out")
def _wash_out(game, pid, slot, ab):
    p = game.players[pid]
    return _move_energy(game, pid, slot, ab, lambda: list(p.bench), lambda: [p.active] if p.active else [],
                        lambda e: "Water" in game.effective_energy_provides(p.active, e) or CARDS[e["card_id"]].get("energy_type") == "Water")


@active("Bubble Gathering")
def _bubble_gathering(game, pid, slot, ab):
    return _move_energy(game, pid, slot, ab, lambda: [s for s in own(game, pid) if s is not slot], lambda: [slot])


@active("Happy Switch")
def _happy_switch(game, pid, slot, ab):
    return _move_energy(game, pid, slot, ab, lambda: own(game, pid), lambda: own(game, pid), lambda e: is_basic_e(CARDS[e["card_id"]]))


@active("Rocket Brain")
def _rocket_brain(game, pid, slot, ab):
    if any(H.has_ability(game, s, "Watchful Eye") for pl in game.players for s in H.all_slots(pl)):
        return False, "[주시] 특성 때문에 데미지 카운터를 옮길 수 없습니다."
    srcs = [s for s in own(game, pid) if s.damage > 0 and s.card_def.get("owner") == "Team Rocket"]
    if not srcs:
        return False, "데미지 카운터가 있는 로켓단의 포켓몬이 없습니다."

    def from_sl(sl):
        if not sl:
            return
        dsts = [d for d in own(game, pid) if d is not sl]

        def to(dst):
            if dst and sl.damage >= 10:
                sl.damage -= 10
                dst.damage += 10
                log(game, f"🧠 [{ability_name(ab)}] 데미지 카운터 1개 이동", "ability")
        ask_slot(game, pid, pid, "🧠 데미지 카운터를 받을 포켓몬", dsts, to,
                 ai_pick=lambda ss: max(ss, key=lambda s: s.current_hp(game, pid)))

    ask_slot(game, pid, pid, "🧠 데미지 카운터를 옮길 로켓단의 포켓몬", srcs, from_sl, ai_pick=lambda ss: max(ss, key=lambda s: s.damage))
    return True, ability_name(ab)


# =============================================================================
# Draw / search
# =============================================================================
def _draw(game, pid, slot, ab, n, cond=None):
    if cond:
        msg = cond()
        if msg:
            return False, msg
    if not game.players[pid].deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    d = game._draw_cards(pid, n)
    log(game, f"🃏 [{slot.card_def['name']}] 특성 [{ability_name(ab)}] {d}장 드로우", "ability")
    return True, f"{d}장 드로우"


@active("Hurried Gait", "Aerial Draw")
def _draw1(game, pid, slot, ab):
    return _draw(game, pid, slot, ab, 1)


@active("Run Errand")
def _run_errand(game, pid, slot, ab):
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    if _name_once_used(game, pid, "Run Errand"):
        return False, "[심부름] 특성은 한 차례에 1번만 사용할 수 있습니다."
    _mark_name(game, pid, "Run Errand")
    return _draw(game, pid, slot, ab, 2)


@active("Lunar Cycle")
def _lunar_cycle(game, pid, slot, ab):
    p = game.players[pid]
    if not any(s.card_def["en_name"] == "Solrock" for s in own(game, pid)):
        return False, "필드에 솔록이 있어야 합니다."
    if _name_once_used(game, pid, "Lunar Cycle"):
        return False, "[루나 사이클] 특성은 한 차례에 1번만 사용할 수 있습니다."
    e = next((c for c in p.hand if c["card_id"] == "energy-fighting"), None)
    if not e:
        return False, "패에 기본 격투 에너지가 없습니다."
    take(p.hand, e)
    p.discard.append(e)
    _mark_name(game, pid, "Lunar Cycle")
    return _draw(game, pid, slot, ab, 3)


@active("Alluring Wings", "Alluring Light")
def _each_draw(game, pid, slot, ab):
    if ab.get("en_name") == "Alluring Wings" and not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    used(game, slot)
    game._draw_cards(pid, 1)
    game._draw_cards(1 - pid, 1)
    log(game, f"✨ [{ability_name(ab)}] 양 플레이어가 1장씩 드로우", "ability")
    return True, ability_name(ab)


@active("Flaring Magic")
def _flaring_magic(game, pid, slot, ab):
    p = game.players[pid]
    e = next((c for c in p.hand if c["card_id"] == "energy-fire"), None)
    if not e:
        return False, "패에 기본 불꽃 에너지가 없습니다."
    take(p.hand, e)
    p.discard.append(e)
    return _draw(game, pid, slot, ab, max(0, 7 - len(p.hand)))


@active("Run Away Draw")
def _run_away_draw(game, pid, slot, ab):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    d = game._draw_cards(pid, 3)
    if d:
        game.bounce_slot(pid, slot, "deck", keep_attached=True)
    log(game, f"🐍 [{ability_name(ab)}] {d}장 드로우 후 덱으로 돌아갑니다.", "ability")
    return True, ability_name(ab)


@active("Shadowy Envoy")
def _shadowy_envoy(game, pid, slot, ab):
    if not any(CARDS[c]["en_name"] == "Janine's Secret Art" for c in game.played_this_turn.get(pid, [])):
        return False, "이번 차례에 [독수의 비술]을 사용해야 합니다."
    return _draw(game, pid, slot, ab, max(0, 8 - len(game.players[pid].hand)))


@active("Deep Sea Draw")
def _deep_sea_draw(game, pid, slot, ab):
    p = game.players[pid]
    res = _draw(game, pid, slot, ab, 1)
    if res[0] and p.hand:
        def pick(c):
            if take(p.hand, c):
                p.deck.append(c)
        if not p.is_ai:
            pick_cards(game, pid, "🌊 덱 아래에 놓을 패의 카드 (선택)", lambda: list(p.hand), 1, pick)
    return res


@active("Reconstitute")
def _reconstitute(game, pid, slot, ab):
    p = game.players[pid]
    if len(p.hand) < 2:
        return False, "패에서 트래쉬할 카드 2장이 필요합니다."
    used(game, slot)
    state = {"n": 0}

    def pick(c):
        if take(p.hand, c):
            p.discard.append(c)
            state["n"] += 1

    def done():
        if state["n"] >= 2:
            game._draw_cards(pid, 1)
            log(game, f"💾 [{ability_name(ab)}] 2장 트래쉬 후 1장 드로우", "ability")

    pick_cards(game, pid, f"💾 {ability_name(ab)}: 트래쉬할 카드", lambda: list(p.hand), 2, pick,
               ai_rank=lambda c: CARDS[c["card_id"]]["category"] == "energy", on_done=done)
    return True, ability_name(ab)


@active("Flashing Draw")
def _flashing_draw(game, pid, slot, ab):
    p = game.players[pid]
    e = next((x for x in slot.attached_energies if x["card_id"] == "energy-lightning"), None)
    if not e:
        return False, "이 포켓몬에 기본 번개 에너지가 없습니다."
    slot.attached_energies.remove(e)
    p.discard.append(e)
    return _draw(game, pid, slot, ab, max(0, 6 - len(p.hand)))


@active("Up-Tempo")
def _up_tempo(game, pid, slot, ab):
    p = game.players[pid]
    if not p.hand:
        return False, "패에 카드가 없습니다."
    used(game, slot)

    def pick(c):
        if take(p.hand, c):
            p.deck.append(c)
            need = 5 - len(p.hand)
            if need > 0:
                game._draw_cards(pid, need)
            log(game, f"🦆 [{ability_name(ab)}] 패가 5장이 되도록 드로우", "ability")

    pick_cards(game, pid, f"🦆 {ability_name(ab)}: 덱 아래에 놓을 카드", lambda: list(p.hand), 1, pick,
               ai_rank=lambda c: CARDS[c["card_id"]]["category"] == "energy")
    return True, ability_name(ab)


def _search(game, pid, slot, ab, pred, n, title, cond=None):
    if cond:
        msg = cond()
        if msg:
            return False, msg
    if not game.players[pid].deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    game.queue_deck_search(pid, pred, n, f"✨ {ability_name(ab)}: {title}")
    return True, ability_name(ab)


@active("Evolutionary Guidance")
def _evo_guidance(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["category"] == "pokemon" and c.get("stage") != "basic", 1, "진화 포켓몬",
                   cond=lambda: None if slot.attached_energies else "이 포켓몬에 에너지가 붙어 있어야 합니다.")


@active("Call a Buddy")
def _call_a_buddy(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c.get("subtype") == "supporter", 1, "서포터",
                   cond=lambda: None if not game.players[pid].hand else "패가 0장일 때만 사용할 수 있습니다.")


@active("Boom Boom Groove")
def _boom_boom(game, pid, slot, ab):
    a = game.players[pid].active
    return _search(game, pid, slot, ab, None, 1, "가져올 카드",
                   cond=lambda: None if (a and H.has_ability(game, a, "Festival Lead")) else "배틀 포켓몬이 [축제의 리드] 특성을 가져야 합니다.")


@active("Champion's Call")
def _champions_call(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["category"] == "pokemon" and c.get("owner") == "Cynthia", 1, "난천의 포켓몬")


@active("Mammoth Hauler")
def _mammoth(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["category"] == "pokemon", 1, "포켓몬")


@active("Changing Seasons")
def _seasons(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c.get("subtype") == "stadium", 1, "스타디움")


@active("Bonded by the Journey")
def _bonded(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["en_name"] == "Ethan's Adventure", 1, "심향의 모험")


@active("Metallic Signal")
def _metallic_signal(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["category"] == "pokemon" and c.get("stage") != "basic" and c.get("type") == "Metal", 2, "진화 강철 포켓몬")


@active("Gathering of Blossoms")
def _blossoms(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["category"] == "pokemon" and c.get("owner") == "Erika", 1, "민화의 포켓몬")


@active("Scent Collection")
def _scent(game, pid, slot, ab):
    return _search(game, pid, slot, ab, lambda c: c["id"] == "energy-psychic", 2, "기본 초 에너지")


@active("Guiding Dance")
def _guiding_dance(game, pid, slot, ab):
    used(game, slot)
    if not game._flip_coin():
        log(game, f"🪙 [{ability_name(ab)}] 동전 뒷면", "ability")
        return True, "동전 뒷면"
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon", 1, f"✨ {ability_name(ab)}: 포켓몬")
    return True, ability_name(ab)


@active("Nighttime Maneuvers")
def _nighttime(game, pid, slot, ab):
    p = game.players[pid]
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    game.queue_put_on_top(pid, 1)
    return True, ability_name(ab)


def _top_n_to_hand(game, pid, slot, ab, n_top, pred, title, rest="shuffle", need_active=False):
    p = game.players[pid]
    if need_active and not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    top = p.deck[:n_top]

    def pick(c):
        if take(p.deck, c):
            p.hand.append(c)

    def done():
        if rest == "bottom":
            left = [c for c in top if c in p.deck]
            for c in left:
                take(p.deck, c)
            game.rng.shuffle(left)
            p.deck.extend(left)
        else:
            game.rng.shuffle(p.deck)

    pick_cards(game, pid, f"✨ {ability_name(ab)}: {title}", lambda: [c for c in top if c in p.deck and pred(CARDS[c["card_id"]])], 1, pick, on_done=done)
    return True, ability_name(ab)


@active("Attract Customers")
def _attract(game, pid, slot, ab):
    return _top_n_to_hand(game, pid, slot, ab, 6, lambda c: c.get("subtype") == "supporter", "서포터", need_active=True)


@active("Energizing Present")
def _energizing_present(game, pid, slot, ab):
    return _top_n_to_hand(game, pid, slot, ab, 6, lambda c: c["category"] == "energy", "에너지", rest="bottom", need_active=True)


@active("Snack Seek")
def _snack_seek(game, pid, slot, ab):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    top = p.deck[0]

    def cb(v):
        if v == "discard" and p.deck and p.deck[0] is top:
            p.discard.append(p.deck.pop(0))
            log(game, f"🍪 [{ability_name(ab)}] 덱 위 카드를 트래쉬했습니다.", "ability")

    ai_v = "discard" if CARDS[top["card_id"]]["category"] == "energy" else "keep"
    ask(game, pid, f"🍪 덱 맨 위 카드: [{CARDS[top['card_id']]['name']}]", [
        {"value": "keep", "label": "그대로 둔다"}, {"value": "discard", "label": "트래쉬한다"}], cb, ai_v)
    return True, ability_name(ab)


@active("Evidence Gathering")
def _evidence(game, pid, slot, ab):
    p = game.players[pid]
    if not p.hand or not p.deck:
        return False, "패와 덱에 카드가 있어야 합니다."
    used(game, slot)

    def pick(c):
        if take(p.hand, c):
            p.hand.append(p.deck.pop(0))
            p.deck.insert(0, c)
            log(game, f"🔍 [{ability_name(ab)}] 패의 카드와 덱 맨 위 카드를 바꿨습니다.", "ability")

    pick_cards(game, pid, f"🔍 {ability_name(ab)}: 덱 위 카드와 바꿀 패의 카드", lambda: list(p.hand), 1, pick,
               ai_rank=lambda c: CARDS[c["card_id"]]["category"] == "energy")
    return True, ability_name(ab)


# =============================================================================
# Healing
# =============================================================================
def _heal_pick(game, pid, slot, ab, amt, pool_fn=None, cond=None):
    if cond:
        msg = cond()
        if msg:
            return False, msg
    pool = [s for s in (pool_fn() if pool_fn else own(game, pid)) if s.damage > 0]
    if not pool:
        return False, "회복할 포켓몬이 없습니다."
    used(game, slot)

    def cb(sl):
        if sl:
            h = H.heal_slot(game, pid, sl, amt)
            log(game, f"💖 [{ability_name(ab)}] [{sl.card_def['name']}] HP {h} 회복", "ability")

    ask_slot(game, pid, pid, f"💖 {ability_name(ab)}: 회복할 포켓몬", pool, cb, ai_pick=lambda ss: max(ss, key=lambda s: s.damage))
    return True, ability_name(ab)


@active("Fermented Juice")
def _fermented(game, pid, slot, ab):
    return _heal_pick(game, pid, slot, ab, 30, cond=lambda: None if H.has_energy_type(game, slot, "Grass") else "이 포켓몬에 풀 에너지가 붙어 있어야 합니다.")


@active("Excited Heal")
def _excited_heal(game, pid, slot, ab):
    return _heal_pick(game, pid, slot, ab, 60, cond=lambda: None if any(
        s.card_def.get("is_mega") and H.is_type(game, s, "Grass") for s in own(game, pid)) else "풀 메가진화 포켓몬 ex가 필드에 있어야 합니다.")


@active("Confectionary Gift", "Share Happiness")
def _heal30(game, pid, slot, ab):
    return _heal_pick(game, pid, slot, ab, 30)


@active("Healing Leaves")
def _healing_leaves(game, pid, slot, ab):
    p = game.players[pid]
    return _heal_pick(game, pid, slot, ab, 20, pool_fn=lambda: [p.active] if p.active else [])


@active("Oceanic Gain")
def _oceanic_gain(game, pid, slot, ab):
    return _heal_pick(game, pid, slot, ab, 50, pool_fn=lambda: [slot],
                      cond=lambda: None if is_active(game, pid, slot) else "배틀필드에 있을 때만 사용할 수 있습니다.")


@active("Lovely Fragrance")
def _lovely(game, pid, slot, ab):
    pool = [s for s in own(game, pid) if s.damage > 0]
    if not pool:
        return False, "회복할 포켓몬이 없습니다."
    used(game, slot)
    for s in pool:
        H.heal_slot(game, pid, s, 30)
    log(game, f"🌸 [{ability_name(ab)}] 내 포켓몬 전원 HP 30 회복", "ability")
    return True, ability_name(ab)


# =============================================================================
# Disruption / status / switching
# =============================================================================
def _status_active(game, pid, slot, ab, status, need_active=True):
    opp = game.players[1 - pid]
    if need_active and not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    if not opp.active:
        return False, "상대 배틀 포켓몬이 없습니다."
    used(game, slot)
    if not H.ability_effects_blocked(game, pid, opp.active):
        opp.active.try_apply_status(game, 1 - pid, status)
    log(game, f"🌀 [{ability_name(ab)}] 상대 배틀 포켓몬이 특수 상태가 되었습니다!", "ability")
    return True, ability_name(ab)


ACTIVE["Calming Light"] = lambda g, pid, s, ab: _status_active(g, pid, s, ab, "asleep")
ACTIVE["Scalding Steam"] = lambda g, pid, s, ab: _status_active(g, pid, s, ab, "burned")


@active("Torrid Scales")
def _torrid(game, pid, slot, ab):
    p = game.players[pid]
    e = next((c for c in p.hand if c["card_id"] == "energy-fire"), None)
    if not e:
        return False, "패에 기본 불꽃 에너지가 없습니다."
    take(p.hand, e)
    p.discard.append(e)
    return _status_active(game, pid, slot, ab, "burned", need_active=False)


@active("Selective Slime")
def _selective_slime(game, pid, slot, ab):
    opp = game.players[1 - pid]
    used(game, slot)
    if not game._flip_coin():
        log(game, f"🪙 [{ability_name(ab)}] 동전 뒷면", "ability")
        return True, "동전 뒷면"

    def cb(v):
        if opp.active and not H.ability_effects_blocked(game, pid, opp.active):
            opp.active.try_apply_status(game, 1 - pid, v)
            log(game, f"🌀 [{ability_name(ab)}] 상대 배틀 포켓몬에게 특수 상태!", "ability")

    ask(game, pid, "🌀 걸 특수 상태 선택", [{"value": "burned", "label": "화상"}, {"value": "confused", "label": "혼란"},
                                        {"value": "poisoned", "label": "독"}], cb, "confused")
    return True, ability_name(ab)


@active("Destructive Headbutting")
def _destructive(game, pid, slot, ab):
    opp = game.players[1 - pid]
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    used(game, slot)
    if game._flip_coin() and opp.active and opp.active.attached_energies and not H.ability_effects_blocked(game, pid, opp.active):
        opp.discard.append(opp.active.attached_energies.pop(0))
        log(game, f"🦖 [{ability_name(ab)}] 앞면! 상대 배틀 포켓몬의 에너지 트래쉬", "ability")
    else:
        log(game, f"🪙 [{ability_name(ab)}] 효과 없음", "ability")
    return True, ability_name(ab)


@active("Boisterous Wind")
def _boisterous(game, pid, slot, ab):
    opp = game.players[1 - pid]
    used(game, slot)
    if game._flip_coin() and opp.active and opp.active.attached_energies and not H.ability_effects_blocked(game, pid, opp.active):
        opp.hand.append(opp.active.attached_energies.pop(0))
        log(game, f"🦋 [{ability_name(ab)}] 앞면! 상대 배틀 포켓몬의 에너지를 패로 되돌림", "ability")
    return True, ability_name(ab)


@active("Sky Hunt")
def _sky_hunt(game, pid, slot, ab):
    opp = game.players[1 - pid]
    used(game, slot)
    if game._flip_coin() and opp.hand:
        c = opp.hand.pop(game.rng.randrange(len(opp.hand)))
        opp.discard.append(c)
        log(game, f"🦅 [{ability_name(ab)}] 앞면! 상대 패의 [{CARDS[c['card_id']]['name']}] 트래쉬", "ability")
    return True, ability_name(ab)


@active("Distorted Future")
def _distorted(game, pid, slot, ab):
    opp = game.players[1 - pid]
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    used(game, slot)
    opp.deck.extend(opp.hand)
    opp.hand = []
    game.rng.shuffle(opp.deck)
    game._draw_cards(1 - pid, 3)
    log(game, f"🔮 [{ability_name(ab)}] 상대는 패를 덱에 섞고 3장을 뽑습니다.", "ability")
    return True, ability_name(ab)


@active("Grand Wing")
def _grand_wing(game, pid, slot, ab):
    opp = game.players[1 - pid]
    used(game, slot)
    n = len(opp.hand)
    game.rng.shuffle(opp.hand)
    opp.deck.extend(opp.hand)
    opp.hand = []
    if n:
        game._draw_cards(1 - pid, 4)
    log(game, f"🦋 [{ability_name(ab)}] 상대는 패를 덱 아래에 놓고 4장을 뽑습니다.", "ability")
    return True, ability_name(ab)


@active("Look for Prey")
def _look_for_prey(game, pid, slot, ab):
    opp = game.players[1 - pid]
    used(game, slot)
    pool = [c for c in opp.hand if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"
            and (CARDS[c["card_id"]].get("hp") or 999) <= 70]
    log(game, f"🦅 상대 패 공개: {', '.join(CARDS[c['card_id']]['name'] for c in opp.hand) or '없음'}", "ability")

    def pick(c):
        if len(opp.bench) < game.max_bench_size(1 - pid) and take(opp.hand, c):
            opp.bench.append(game.new_slot(c))
            log(game, f"🦅 [{ability_name(ab)}] 상대 [{CARDS[c['card_id']]['name']}]을(를) 상대 벤치로!", "ability")

    pick_cards(game, pid, f"🦅 {ability_name(ab)}: 상대 벤치로 내보낼 포켓몬", lambda: [c for c in pool if c in opp.hand], 1, pick)
    return True, ability_name(ab)


def _gust(game, pid, slot, ab, pred=None, confuse=False, flip=False):
    opp = game.players[1 - pid]
    pool = [b for b in opp.bench if (pred is None or pred(b)) and not H.ability_effects_blocked(game, pid, b)]
    if not pool:
        return False, "끌어낼 수 있는 상대 벤치 포켓몬이 없습니다."
    used(game, slot)
    if flip and not game._flip_coin():
        log(game, f"🪙 [{ability_name(ab)}] 동전 뒷면", "ability")
        return True, "동전 뒷면"

    def cb(sl):
        if sl and sl in opp.bench:
            game.switch_active_with_bench(1 - pid, opp.bench.index(sl))
            if confuse:
                sl.try_apply_status(game, 1 - pid, "confused")
            log(game, f"🎯 [{ability_name(ab)}] 상대 [{sl.card_def['name']}]을(를) 끌어냈습니다!", "ability")

    ask_slot(game, pid, 1 - pid, f"🎯 {ability_name(ab)}: 끌어낼 상대 벤치 포켓몬", pool, cb,
             ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)))
    return True, ability_name(ab)


ACTIVE["Maternal Call"] = lambda g, pid, s, ab: _gust(g, pid, s, ab, flip=True)
ACTIVE["Captivating Invitation"] = lambda g, pid, s, ab: _gust(g, pid, s, ab, confuse=True, flip=True)


@active("Beckoning Tail")
def _beckoning(game, pid, slot, ab):
    p = game.players[pid]
    toy = next((c for c in p.hand if CARDS[c["card_id"]]["en_name"] == "Chill Teaser Toy"), None)
    if not toy:
        return False, "패에 [장난감캐처]가 있어야 합니다."
    if not game.players[1 - pid].bench:
        return False, "상대 벤치에 포켓몬이 없습니다."
    take(p.hand, toy)
    p.discard.append(toy)
    return _gust(game, pid, slot, ab)


@active("Slippery Oil")
def _slippery_oil(game, pid, slot, ab):
    opp = game.players[1 - pid]
    if not opp.bench:
        return False, "상대 벤치에 포켓몬이 없습니다."
    used(game, slot)
    switch_out_opponent(game, pid)
    return True, ability_name(ab)


def _switch_self(game, pid, slot, ab, pred=None, after=None):
    p = game.players[pid]
    pool = [b for b in p.bench if pred is None or pred(b)]
    if not pool:
        return False, "교체할 벤치 포켓몬이 없습니다."
    used(game, slot)

    def cb(sl):
        if sl and sl in p.bench:
            old = p.active
            game.switch_active_with_bench(pid, p.bench.index(sl))
            log(game, f"🔄 [{ability_name(ab)}] [{sl.card_def['name']}] 배틀필드로!", "ability")
            if after:
                after(old, sl)

    ask_slot(game, pid, pid, f"🔄 {ability_name(ab)}: 배틀필드로 내보낼 벤치 포켓몬", pool, cb,
             ai_pick=lambda ss: max(ss, key=lambda s: (len(s.attached_energies), s.current_hp(game, pid))))
    return True, ability_name(ab)


@active("Sky Transport")
def _sky_transport(game, pid, slot, ab):
    return _switch_self(game, pid, slot, ab)


@active("Torrential Whirlpool")
def _torrential_whirlpool(game, pid, slot, ab):
    return _switch_self(game, pid, slot, ab, after=lambda o, n: switch_out_opponent(game, pid))


@active("Subjugating Chains")
def _subjugating(game, pid, slot, ab):
    if _name_once_used(game, pid, "Subjugating Chains"):
        return False, "[지배의 사슬] 특성은 한 차례에 1번만 사용할 수 있습니다."
    _mark_name(game, pid, "Subjugating Chains")
    return _switch_self(game, pid, slot, ab, pred=lambda b: H.is_type(game, b, "Darkness") and b.card_def["en_name"] != "Pecharunt ex",
                        after=lambda o, n: n.try_apply_status(game, pid, "poisoned"))


def _bench_to_active(game, pid, slot, ab, cond=None):
    p = game.players[pid]
    if is_active(game, pid, slot) or slot not in p.bench:
        return False, "벤치에 있을 때만 사용할 수 있습니다."
    if cond:
        msg = cond()
        if msg:
            return False, msg
    used(game, slot)
    game.switch_active_with_bench(pid, p.bench.index(slot))
    log(game, f"🔄 [{ability_name(ab)}] [{slot.card_def['name']}]이(가) 배틀필드로 나왔습니다!", "ability")
    return True, ability_name(ab)


@active("Showtime")
def _showtime(game, pid, slot, ab):
    return _bench_to_active(game, pid, slot, ab)


@active("Excited Dash")
def _excited_dash(game, pid, slot, ab):
    return _bench_to_active(game, pid, slot, ab, cond=lambda: None if any(s.card_def.get("is_mega") for s in own(game, pid)) else "메가진화 포켓몬 ex가 필드에 있어야 합니다.")


@active("Teleporter")
def _teleporter(game, pid, slot, ab):
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    if not game.players[pid].bench:
        return False, "벤치에 포켓몬이 없으면 사용할 수 없습니다."
    used(game, slot)
    game.bounce_slot(pid, slot, "deck", keep_attached=True)
    return True, ability_name(ab)


@active("Flustered Leap")
def _flustered(game, pid, slot, ab):
    p = game.players[pid]
    if is_active(game, pid, slot):
        return False, "벤치에 있을 때만 사용할 수 있습니다."
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    used(game, slot)
    p.discard.append(p.deck.pop())
    p.discard.extend(list(slot.attached_energies) + ([slot.attached_tool] if slot.attached_tool else []))
    p.discard.extend(slot.stack[:-1])
    slot.attached_energies = []
    slot.attached_tool = None
    p.bench.remove(slot)
    p.deck.insert(0, slot.stack[-1])
    log(game, f"🦆 [{ability_name(ab)}] [{slot.card_def['name']}]을(를) 덱 맨 위에 놓았습니다.", "ability")
    return True, ability_name(ab)


@active("Gentle Fin")
def _gentle_fin(game, pid, slot, ab):
    p = game.players[pid]
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    if len(p.bench) >= game.max_bench_size(pid):
        return False, "벤치가 가득 찼습니다."
    pool_fn = lambda: [c for c in p.discard if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"
                       and (CARDS[c["card_id"]].get("hp") or 999) <= 70]
    if not pool_fn():
        return False, "트래쉬에 HP 70 이하의 기본 포켓몬이 없습니다."
    used(game, slot)

    def pick(c):
        if take(p.discard, c):
            p.bench.append(game.new_slot(c))
            log(game, f"🐟 [{ability_name(ab)}] [{CARDS[c['card_id']]['name']}]을(를) 벤치로!", "ability")

    pick_cards(game, pid, f"🐟 {ability_name(ab)}: 벤치로 내보낼 포켓몬", pool_fn, 1, pick)
    return True, ability_name(ab)


@active("Ancient Wing")
def _ancient_wing(game, pid, slot, ab):
    opp = game.players[1 - pid]
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    pool = [s for s in H.all_slots(opp) if len(s.stack) >= 2 and not H.ability_effects_blocked(game, pid, s)]
    if not pool:
        return False, "진화한 상대 포켓몬이 없습니다."
    used(game, slot)

    def cb(sl):
        if sl and len(sl.stack) >= 2:
            top = sl.stack.pop()
            sl.uid, sl.card_id = sl.stack[-1]["uid"], sl.stack[-1]["card_id"]
            sl.clear_combat_effects()
            opp.hand.append(top)
            log(game, f"🦖 [{ability_name(ab)}] 상대 [{CARDS[top['card_id']]['name']}]을(를) 퇴화시켰습니다!", "ability")

    ask_slot(game, pid, 1 - pid, f"🦖 {ability_name(ab)}: 퇴화시킬 상대 포켓몬", pool, cb,
             ai_pick=lambda ss: max(ss, key=lambda s: s.card_def.get("prize_value", 1)))
    return True, ability_name(ab)


@active("Mortal Shuriken")
def _mortal_shuriken(game, pid, slot, ab):
    p, opp = game.players[pid], game.players[1 - pid]
    if not is_active(game, pid, slot):
        return False, "배틀필드에 있을 때만 사용할 수 있습니다."
    e = next((c for c in p.hand if c["card_id"] == "energy-water"), None)
    if not e:
        return False, "패에 기본 물 에너지가 없습니다."
    take(p.hand, e)
    p.discard.append(e)
    used(game, slot)

    def cb(sl):
        if sl:
            H.place_counters(game, pid, sl, 60, "ability")
            log(game, f"🥷 [{ability_name(ab)}] 상대 [{sl.card_def['name']}]에게 데미지 카운터 6개!", "ability")

    ask_slot(game, pid, 1 - pid, f"🥷 {ability_name(ab)}: 데미지 카운터 6개를 올릴 상대 포켓몬", H.all_slots(opp), cb,
             ai_pick=lambda ss: min(ss, key=lambda s: (s.current_hp(game, 1 - pid) > 60, -s.card_def.get("prize_value", 1), s.current_hp(game, 1 - pid))))
    return True, ability_name(ab)


@active("Torrential Heart")
def _torrential_heart(game, pid, slot, ab):
    used(game, slot)
    slot.damage += 50
    slot.torrential_heart_turn = game.turn_number
    log(game, f"💢 [{ability_name(ab)}] 데미지 카운터 5개를 올리고 이번 차례 기술 +120!", "ability")
    return True, ability_name(ab)


@active("Emergency Evolution")
def _emergency_evolution(game, pid, slot, ab):
    p = game.players[pid]
    if slot.current_hp(game, pid) > 30:
        return False, "남은 HP가 30 이하일 때만 사용할 수 있습니다."
    evo = next((c for c in p.deck if CARDS[c["card_id"]]["en_name"] in ("Unfezant", "Unfezant ex")), None)
    if not evo:
        return False, "덱에 켄호로우가 없습니다."
    used(game, slot)
    take(p.deck, evo)
    slot.evolve(evo, game.turn_number)
    game.rng.shuffle(p.deck)
    log(game, f"🕊️ [{ability_name(ab)}] [{slot.card_def['name']}](으)로 긴급 진화!", "evolve")
    from engine.effect_interpreter import trigger_on_evolve_ability
    trigger_on_evolve_ability(game, pid, slot, from_hand=False)
    return True, ability_name(ab)


@active("Spiteful Evolution")
def _spiteful_evolution(game, pid, slot, ab):
    p = game.players[pid]
    pool = [c for c in p.hand if CARDS[c["card_id"]].get("evolves_from") == slot.card_def["en_name"]]
    if not pool:
        return False, "패에 이 포켓몬에서 진화하는 카드가 없습니다."
    used(game, slot)

    def pick(c):
        if take(p.hand, c):
            slot.evolve(c, game.turn_number)
            slot.damage += 20
            log(game, f"👻 [{ability_name(ab)}] [{slot.card_def['name']}](으)로 진화! (데미지 카운터 2개)", "evolve")
            from engine.effect_interpreter import trigger_on_evolve_ability
            trigger_on_evolve_ability(game, pid, slot)

    pick_cards(game, pid, f"👻 {ability_name(ab)}: 진화 카드", lambda: [c for c in pool if c in p.hand], 1, pick)
    return True, ability_name(ab)


# =============================================================================
# ON BENCH ("When you play this Pokémon from your hand onto your Bench")
# =============================================================================
def _may(game, pid, title, fn, ai=True):
    def cb(v):
        if v == "yes":
            fn()
    ask(game, pid, title, [{"value": "yes", "label": "사용한다"}, {"value": "no", "label": "사용하지 않는다"}], cb, "yes" if ai else "no")


@on_bench("Battle-Hardened")
def _battle_hardened(game, pid, slot, ab):
    p = game.players[pid]
    if not any(c["card_id"] == "energy-fighting" for c in p.hand):
        return

    def run():
        es = [c for c in p.hand if c["card_id"] == "energy-fighting"][:2]
        for e in es:
            take(p.hand, e)
            slot.attached_energies.append(e)
        log(game, f"🐻 [{ability_name(ab)}] 기본 격투 에너지 {len(es)}장 부착!", "ability")
    _may(game, pid, f"🐻 {ability_name(ab)}: 패의 기본 격투 에너지를 최대 2장 붙일까요?", run)


@on_bench("Snow Sink")
def _snow_sink(game, pid, slot, ab):
    if not game.stadium:
        return

    def run():
        game.discard_stadium()
        log(game, f"❄️ [{ability_name(ab)}] 스타디움을 트래쉬했습니다.", "ability")
    _may(game, pid, f"❄️ {ability_name(ab)}: 스타디움을 트래쉬할까요?", run, ai=game.stadium["owner_pid"] != pid)


@on_bench("Sudden Shearing")
def _sudden_shearing(game, pid, slot, ab):
    opp = game.players[1 - pid]
    if not opp.deck:
        return

    def run():
        opp.discard.append(opp.deck.pop(0))
        log(game, f"🐜 [{ability_name(ab)}] 상대 덱 위 1장 트래쉬", "ability")
        check_startling_drop(game, 1 - pid, [opp.discard[-1]])
    _may(game, pid, f"🐜 {ability_name(ab)}: 상대 덱 위 1장을 트래쉬할까요?", run)


@on_bench("Obliging Heal")
def _obliging_heal(game, pid, slot, ab):
    a = game.players[pid].active
    if not a or (a.damage <= 0 and not a.statuses):
        return

    def run():
        H.heal_slot(game, pid, a, 30)
        if a.statuses:
            a.statuses.pop(0)
        log(game, f"💗 [{ability_name(ab)}] 배틀 포켓몬 HP 30 회복 + 특수 상태 회복", "ability")
    _may(game, pid, f"💗 {ability_name(ab)}: 배틀 포켓몬을 회복할까요?", run)


@on_bench("Impromptu Carrier")
def _impromptu(game, pid, slot, ab):
    p = game.players[pid]
    if slot.attached_tool or not any(CARDS[c["card_id"]].get("subtype") == "tool" for c in p.deck):
        return

    def pick(c):
        if not slot.attached_tool and take(p.deck, c):
            slot.attached_tool = c
            log(game, f"🦆 [{ability_name(ab)}] 도구 [{CARDS[c['card_id']]['name']}] 장착!", "ability")

    pick_cards(game, pid, f"🦆 {ability_name(ab)}: 장착할 도구", lambda: [c for c in p.deck if CARDS[c["card_id"]].get("subtype") == "tool"], 1, pick,
               on_done=lambda: game.rng.shuffle(p.deck))


@on_bench("Dig Dig Dig")
def _dig(game, pid, slot, ab):
    p = game.players[pid]

    def run():
        es = [c for c in p.deck if c["card_id"] == "energy-fighting"][:3]
        for e in es:
            take(p.deck, e)
            p.discard.append(e)
        game.rng.shuffle(p.deck)
        log(game, f"⛏️ [{ability_name(ab)}] 덱의 기본 격투 에너지 {len(es)}장 트래쉬", "ability")
    _may(game, pid, f"⛏️ {ability_name(ab)}: 덱의 기본 격투 에너지를 최대 3장 트래쉬할까요?", run)


@on_bench("Rapid Vernier")
def _rapid_vernier(game, pid, slot, ab):
    p = game.players[pid]

    def run():
        if slot not in p.bench:
            return
        game.switch_active_with_bench(pid, p.bench.index(slot))
        moved = 0
        for s in own(game, pid):
            if s is slot:
                continue
            for e in list(s.attached_energies):
                s.attached_energies.remove(e)
                slot.attached_energies.append(e)
                moved += 1
        log(game, f"🗡️ [{ability_name(ab)}] 배틀필드로 교체 + 에너지 {moved}장 이동", "ability")
    _may(game, pid, f"🗡️ {ability_name(ab)}: 배틀 포켓몬과 교체하고 에너지를 모두 옮길까요?", run)


@on_bench("Ruler's Roar")
def _rulers_roar(game, pid, slot, ab):
    p = game.players[pid]
    if not p.deck or slot.ability_used_turn == game.turn_number:
        return

    def run():
        slot.ability_used_turn = game.turn_number
        top = p.deck[:4]
        e = next((c for c in top if is_basic_e(CARDS[c["card_id"]])), None)
        if e:
            take(p.deck, e)
            slot.attached_energies.append(e)
        game.rng.shuffle(p.deck)
        log(game, f"🐉 [{ability_name(ab)}] 덱 위 4장 중 기본 에너지 부착", "ability")
    _may(game, pid, f"🐉 {ability_name(ab)}: 사용할까요?", run)


# =============================================================================
# ON EVOLVE ("When you play this Pokémon from your hand to evolve 1 of your Pokémon")
# =============================================================================
@on_evolve("Psychic Draw")
def _psychic_draw(game, pid, slot, ab):
    _may(game, pid, f"🥄 {ability_name(ab)}: 3장 뽑을까요?", lambda: game._draw_cards(pid, 3))


@on_evolve("Haphazard Hammer")
def _haphazard(game, pid, slot, ab):
    opp = game.players[1 - pid]

    def run():
        if game._flip_coin() and opp.active and opp.active.attached_energies and not H.ability_effects_blocked(game, pid, opp.active):
            opp.discard.append(opp.active.attached_energies.pop(0))
            log(game, f"🔨 [{ability_name(ab)}] 앞면! 상대 에너지 트래쉬", "ability")
    _may(game, pid, f"🔨 {ability_name(ab)}: 사용할까요?", run)


@on_evolve("Enriching Melody")
def _enriching_melody(game, pid, slot, ab):
    pool = [s for s in own(game, pid) if s.damage > 0]
    if not pool:
        return
    ask_slot(game, pid, pid, f"🎵 {ability_name(ab)}: HP를 모두 회복할 포켓몬", pool,
             lambda sl: sl and H.heal_slot(game, pid, sl, None), ai_pick=lambda ss: max(ss, key=lambda s: s.damage), allow_skip=True)


@on_evolve("Energized Steps")
def _energized_steps(game, pid, slot, ab):
    _top_attach(game, pid, slot, ab, 4, is_basic_e, lambda: own(game, pid))


@on_evolve("Prison Panic")
def _prison_panic(game, pid, slot, ab):
    opp = game.players[1 - pid]
    if opp.active and not H.ability_effects_blocked(game, pid, opp.active):
        _may(game, pid, f"🌀 {ability_name(ab)}: 상대를 혼란 상태로 만들까요?", lambda: opp.active.try_apply_status(game, 1 - pid, "confused"))


def _evo_bench_search(names):
    def fn(game, pid, slot, ab):
        if len(game.players[pid].bench) < game.max_bench_size(pid):
            game.queue_bench_search(pid, lambda c: c["en_name"] in names, 1, f"✨ {ability_name(ab)}: 벤치로 내보낼 포켓몬")
    return fn


ON_EVOLVE["Cast-Off Shell"] = _evo_bench_search({"Shedinja"})
ON_EVOLVE["Multiplying Cocoon"] = _evo_bench_search({"Silcoon", "Cascoon"})


def _evo_gust(pred=None):
    def fn(game, pid, slot, ab):
        opp = game.players[1 - pid]
        pool = [b for b in opp.bench if (pred is None or pred(game, b)) and not H.ability_effects_blocked(game, pid, b)]
        if not pool:
            return

        def cb(sl):
            if sl and sl in opp.bench:
                game.switch_active_with_bench(1 - pid, opp.bench.index(sl))
                log(game, f"🎯 [{ability_name(ab)}] 상대 [{sl.card_def['name']}]을(를) 끌어냈습니다!", "ability")

        ask_slot(game, pid, 1 - pid, f"🎯 {ability_name(ab)}: 끌어낼 상대 벤치 포켓몬", pool, cb,
                 ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)), allow_skip=True)
    return fn


ON_EVOLVE["Heave-Ho Catcher"] = _evo_gust()
ON_EVOLVE["Defiant Horn"] = _evo_gust()
ON_EVOLVE["Glittering Star Pattern"] = _evo_gust(lambda g, b: b.current_hp(g, H.owner_pid(g, b)) <= 90)


@on_evolve("Assemble Alloy")
def _assemble_alloy(game, pid, slot, ab):
    p = game.players[pid]
    targets = [s for s in own(game, pid) if H.is_type(game, s, "Metal")]
    es = [c for c in p.discard if c["card_id"] == "energy-metal"][:2]
    if not targets or not es:
        return

    def run():
        for i, e in enumerate(es):
            take(p.discard, e)
            targets[i % len(targets)].attached_energies.append(e)
        log(game, f"⚙️ [{ability_name(ab)}] 기본 강철 에너지 {len(es)}장 부착", "ability")
    _may(game, pid, f"⚙️ {ability_name(ab)}: 트래쉬의 기본 강철 에너지를 붙일까요?", run)


@on_evolve("Spike-Clad")
def _spike_clad(game, pid, slot, ab):
    p = game.players[pid]
    es = [c for c in p.discard if CARDS[c["card_id"]]["en_name"] == "Spiky Energy"][:2]
    if not es:
        return

    def run():
        for e in es:
            take(p.discard, e)
            slot.attached_energies.append(e)
    _may(game, pid, f"🦔 {ability_name(ab)}: 트래쉬의 스파이크 에너지를 붙일까요?", run)


@on_evolve("Biting Spree")
def _biting_spree(game, pid, slot, ab):
    opp = game.players[1 - pid]
    state = {"picked": []}

    def step():
        pool = [s for s in H.all_slots(opp) if s not in state["picked"]]
        if len(state["picked"]) >= 2 or not pool:
            return

        def cb(sl):
            if sl:
                state["picked"].append(sl)
                H.place_counters(game, pid, sl, 20, "ability")
                step()

        ask_slot(game, pid, 1 - pid, f"🦇 {ability_name(ab)}: 데미지 카운터 2개를 올릴 상대 포켓몬 ({len(state['picked']) + 1}/2)", pool, cb,
                 ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)), allow_skip=True)

    step()


@on_evolve("Sneaky Bite")
def _sneaky_bite(game, pid, slot, ab):
    opp = game.players[1 - pid]
    ask_slot(game, pid, 1 - pid, f"🦇 {ability_name(ab)}: 데미지 카운터 2개를 올릴 상대 포켓몬", H.all_slots(opp),
             lambda sl: sl and H.place_counters(game, pid, sl, 20, "ability"),
             ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)), allow_skip=True)


@on_evolve("Wicked Tail")
def _wicked_tail(game, pid, slot, ab):
    opp = game.players[1 - pid]

    def run():
        heads = sum(1 for _ in range(2) if game._flip_coin())
        for _ in range(min(heads, len(opp.hand))):
            opp.deck.append(opp.hand.pop(game.rng.randrange(len(opp.hand))))
        game.rng.shuffle(opp.deck)
        log(game, f"🐒 [{ability_name(ab)}] 앞면 {heads}회! 상대 패 {heads}장을 덱으로", "ability")
    _may(game, pid, f"🐒 {ability_name(ab)}: 사용할까요?", run)


@on_evolve("Inviting Wink")
def _inviting_wink(game, pid, slot, ab):
    opp = game.players[1 - pid]

    def put(c):
        if len(opp.bench) < game.max_bench_size(1 - pid) and take(opp.hand, c):
            opp.bench.append(game.new_slot(c))

    pick_cards(game, pid, f"😉 {ability_name(ab)}: 상대 벤치로 내보낼 상대 패의 기본 포켓몬",
               lambda: [c for c in opp.hand if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"],
               game.max_bench_size(1 - pid) - len(opp.bench), put, ai_rank=lambda c: -(CARDS[c["card_id"]].get("hp") or 0))


@on_evolve("Time to Chow Down")
def _chow_down(game, pid, slot, ab):
    p = game.players[pid]
    pool = [s for s in own(game, pid) if H.is_evolution(s.card_def) and s.damage > 0]
    if not pool:
        return

    def run():
        for s in pool:
            if H.heal_slot(game, pid, s, None):
                p.discard.extend(s.attached_energies)
                s.attached_energies = []
        log(game, f"🐶 [{ability_name(ab)}] 진화 포켓몬들 HP 전부 회복 (에너지 트래쉬)", "ability")
    _may(game, pid, f"🐶 {ability_name(ab)}: 진화 포켓몬을 모두 회복할까요? (에너지 트래쉬)", run,
         ai=sum(s.damage for s in pool) >= 100)


@on_evolve("Wafting Heal")
def _wafting_heal(game, pid, slot, ab):
    p = game.players[pid]
    a = p.active
    if not a or a.damage <= 0 or not H.is_type(game, a, "Grass"):
        return

    def run():
        if H.heal_slot(game, pid, a, None):
            p.discard.extend(a.attached_energies)
            a.attached_energies = []
    _may(game, pid, f"🌿 {ability_name(ab)}: 배틀 포켓몬을 모두 회복할까요? (에너지 트래쉬)", run, ai=a.damage >= 100)


@on_evolve("Greedy Order")
def _greedy_order(game, pid, slot, ab):
    p = game.players[pid]

    def pick(c):
        if take(p.discard, c):
            p.hand.append(c)

    pick_cards(game, pid, f"🥪 {ability_name(ab)}: 패로 가져올 페퍼의 샌드위치",
               lambda: [c for c in p.discard if CARDS[c["card_id"]]["en_name"] == "Arven's Sandwich"], 2, pick)


@on_evolve("Punk Up")
def _punk_up(game, pid, slot, ab):
    p = game.players[pid]
    targets = [s for s in own(game, pid) if s.card_def.get("owner") == "Marnie"]
    if not targets:
        return

    def run():
        es = [c for c in p.deck if c["card_id"] == "energy-darkness"][:5]
        for i, e in enumerate(es):
            take(p.deck, e)
            (slot if i < 3 else targets[i % len(targets)]).attached_energies.append(e)
        game.rng.shuffle(p.deck)
        log(game, f"🎸 [{ability_name(ab)}] 기본 악 에너지 {len(es)}장 부착!", "ability")
    _may(game, pid, f"🎸 {ability_name(ab)}: 덱에서 기본 악 에너지를 최대 5장 붙일까요?", run)


def trigger(game, pid: int, slot, kind: str) -> bool:
    """Runs ON_BENCH / ON_EVOLVE abilities of slot. Returns True if a dedicated handler ran."""
    table = ON_BENCH if kind == "bench" else ON_EVOLVE
    ran = False
    if not H.abilities_active(game, slot):
        return False
    for ab in slot.card_def.get("abilities") or []:
        fn = table.get(ab.get("en_name"))
        if fn:
            fn(game, pid, slot, ab)
            ran = True
    return ran


# =============================================================================
# Event hooks called by TCGGame
# =============================================================================
def on_switched_in(game, pid: int, old, new) -> None:
    p = game.players[pid]
    opp_pid = 1 - pid
    my_turn = game.active_player == pid and game.phase == "main"
    # Opponent's "whenever your opponent's Active Pokémon moves to the Bench during their turn"
    if my_turn and old is not None and old in p.bench:
        for s in H.all_slots(game.players[opp_pid]):
            if H.has_ability(game, s, "Holes"):
                old.damage += 20
                log(game, f"🕳️ [구멍] 벤치로 이동한 [{old.card_def['name']}]에게 데미지 카운터 2개!", "ability")
            if H.has_ability(game, s, "Lava Zone") and new is not None:
                new.try_apply_status(game, pid, "burned")
                log(game, f"🌋 [용암지대] [{new.card_def['name']}]이(가) 화상 상태가 되었습니다!", "ability")
        oa = game.players[opp_pid].active
        if oa and H.has_ability(game, oa, "Swirling Prose") and new is not None:
            new.try_apply_status(game, pid, "confused")
            log(game, f"🌀 [{new.card_def['name']}]이(가) 혼란 상태가 되었습니다!", "ability")
    if not my_turn:
        return
    # Own "when this Pokémon moves from your Bench to the Active Spot"
    if new is not None and new.ability_used_turn != game.turn_number:
        if H.has_ability(game, new, "Buzzing Boost"):
            def run_bb():
                new.ability_used_turn = game.turn_number
                es = [c for c in p.deck if c["card_id"] == "energy-grass"][:3]
                for e in es:
                    take(p.deck, e)
                    new.attached_energies.append(e)
                game.rng.shuffle(p.deck)
                log(game, f"🐉 [윙윙부스트] 기본 풀 에너지 {len(es)}장 부착!", "ability")
            _may(game, pid, "🐉 윙윙부스트: 덱에서 기본 풀 에너지를 최대 3장 붙일까요?", run_bb)
        if H.has_ability(game, new, "Metal Road"):
            def run_mr():
                new.ability_used_turn = game.turn_number
                for s in own(game, pid):
                    if s is new:
                        continue
                    for e in [x for x in s.attached_energies if "Metal" in game.effective_energy_provides(s, x)]:
                        s.attached_energies.remove(e)
                        new.attached_energies.append(e)
                log(game, "⚙️ [메탈로드] 강철 에너지를 모았습니다!", "ability")
            _may(game, pid, "⚙️ 메탈로드: 다른 포켓몬의 강철 에너지를 모두 옮길까요?", run_mr)
        if new.card_def["en_name"] == "Mega Latias ex":
            lat = next((s for s in own(game, pid) if H.has_ability(game, s, "Lustrous Assist") and s.ability_used_turn != game.turn_number), None)
            if lat:
                def run_la():
                    lat.ability_used_turn = game.turn_number
                    for b in p.bench:
                        new.attached_energies.extend(b.attached_energies)
                        b.attached_energies = []
                    log(game, "💎 [광채 어시스트] 벤치의 에너지를 메가라티아스 ex에게 모았습니다!", "ability")
                _may(game, pid, "💎 광채 어시스트: 벤치 포켓몬의 에너지를 모두 옮길까요?", run_la)
    # Own "when this Pokémon moves from the Active Spot to your Bench"
    if old is not None and old in p.bench and old.ability_used_turn != game.turn_number:
        if H.has_ability(game, old, "Fall Back to Reload"):
            def run_fb():
                old.ability_used_turn = game.turn_number
                es = [c for c in p.hand if c["card_id"] == "energy-water"][:2]
                for e in es:
                    take(p.hand, e)
                    old.attached_energies.append(e)
                log(game, f"🦞 [후퇴 장전] 기본 물 에너지 {len(es)}장 부착", "ability")
            if any(c["card_id"] == "energy-water" for c in p.hand):
                _may(game, pid, "🦞 후퇴 장전: 패의 기본 물 에너지를 최대 2장 붙일까요?", run_fb)
        if H.has_ability(game, old, "Zero to Hero"):
            hero = next((c for c in p.deck if CARDS[c["card_id"]]["en_name"] == "Palafin ex"), None)
            if hero:
                def run_zh():
                    if old not in p.bench or not take(p.deck, hero):
                        return
                    old.ability_used_turn = game.turn_number
                    prev = old.stack[-1]
                    old.stack[-1] = dict(hero)
                    old.uid, old.card_id = hero["uid"], hero["card_id"]
                    p.deck.append(prev)
                    game.rng.shuffle(p.deck)
                    log(game, "🐬 [제로투히어로] 마이티돌핀 ex로 교체!", "ability")
                _may(game, pid, "🐬 제로투히어로: 덱의 [마이티돌핀 ex]와 바꿀까요?", run_zh)


def on_energy_attached(game, pid: int, slot, card, from_hand: bool = True) -> None:
    if not from_hand or CARDS[card["card_id"]]["category"] != "energy":
        return
    p = game.players[pid]
    if p.active and H.has_ability(game, p.active, "Auto Heal") and slot.damage > 0:
        h = H.heal_slot(game, pid, slot, 90)
        log(game, f"🤖 [오토힐] [{slot.card_def['name']}] HP {h} 회복", "ability")
    if any(H.has_ability(game, s, "Gnawing Curse") for s in H.all_slots(game.players[1 - pid])):
        slot.damage += 20
        log(game, f"👻 [갉아먹는 저주] [{slot.card_def['name']}]에게 데미지 카운터 2개!", "ability")


def on_evolved_from_hand(game, pid: int, slot) -> None:
    if any(H.has_ability(game, s, "Darkest Impulse") for s in H.all_slots(game.players[1 - pid])):
        slot.damage += 40
        log(game, f"🌑 [어둠의 충동] 진화한 [{slot.card_def['name']}]에게 데미지 카운터 4개!", "ability")


def retreat_fails(game, pid: int) -> bool:
    """Slimy Sliding: when the opponent's Active retreats, they flip a coin; tails = no retreat."""
    if any(H.has_ability(game, s, "Slimy Sliding") for s in H.all_slots(game.players[1 - pid])):
        if not game._flip_coin():
            log(game, "🐌 [미끈미끈 슬라이딩] 동전 뒷면! 후퇴하지 못했습니다.", "ability")
            return True
    return False


def hand_bench_allowed(game, pid: int, cdef: dict) -> Optional[str]:
    """Emergency Rotation / Excited Dive let an Evolution Pokémon be put onto the Bench from the hand."""
    names = [a.get("en_name") for a in (cdef.get("abilities") or [])]
    opp = game.players[1 - pid]
    if "Emergency Rotation" in names:
        if any(s.card_def.get("stage") == "stage2" for s in H.all_slots(opp)):
            return "ok"
        return "상대 필드에 2진화 포켓몬이 있어야 합니다."
    if "Excited Dive" in names:
        if any(s.card_def.get("is_mega") and H.is_type(game, s, "Colorless") for s in own(game, pid)):
            return "ok"
        return "무색 메가진화 포켓몬 ex가 필드에 있어야 합니다."
    return None


def check_startling_drop(game, owner_pid: int, milled: list) -> None:
    """Ferrothorn - Startling Drop: discarded from deck by the opponent → opponent discards top 8 of their deck."""
    for c in milled:
        if any(a.get("en_name") == "Startling Drop" for a in (CARDS[c["card_id"]].get("abilities") or [])):
            op = game.players[1 - owner_pid]
            n = min(8, len(op.deck))
            op.discard.extend(op.deck[:n])
            del op.deck[:n]
            log(game, f"🌵 [깜짝 낙하] 상대 덱 위 {n}장을 트래쉬!", "ability")


def on_end_of_turn(game, ended_pid: int) -> None:
    return None


def on_pokemon_ko(game, victim_pid: int, slot, is_active: bool) -> None:
    return None


def handle_option_prompt(game, pid, prompt, val) -> None:
    return None


# Abilities that trigger automatically or are used from the hand: explain instead of "condition not met".
for _n in ("Lustrous Assist", "Metal Road", "Buzzing Boost", "Fall Back to Reload", "Zero to Hero"):
    ACTIVE[_n] = lambda g, pid, s, ab: (False, "이 특성은 포켓몬이 배틀필드/벤치로 이동할 때 자동으로 발동합니다.")
for _n in ("Excited Dive", "Emergency Rotation"):
    ACTIVE[_n] = lambda g, pid, s, ab: (False, "이 특성은 패에 있을 때 사용합니다. 패의 이 카드를 벤치로 끌어다 놓으세요.")
