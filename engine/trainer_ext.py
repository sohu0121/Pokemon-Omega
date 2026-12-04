"""
Dedicated handlers for Trainer cards whose effects the generic text interpreter can't express.

Every handler has the signature  handler(game, pid, card_inst, cdef) -> (ok, message)
and is responsible for consuming the card (game._consume_trainer_card) once it is legal to play.

Player decisions use small helpers that either ask the human player through a generic
"choose_option" prompt (with a Python callback) or decide immediately for the AI.
"""

from typing import Callable, Dict, List, Optional, Tuple

from engine.cards import CARDS
from engine import effect_hooks as H

Result = Tuple[bool, str]
HANDLERS: Dict[str, Callable] = {}


def handler(*names):
    def deco(fn):
        for n in names:
            HANDLERS[n] = fn
        return fn
    return deco


def execute(game, pid: int, card_inst: dict, cdef: dict) -> Optional[Result]:
    fn = HANDLERS.get(cdef.get("en_name"))
    if fn is None:
        return None
    return fn(game, pid, card_inst, cdef)


# =============================================================================
# Prompt helpers
# =============================================================================
def ask(game, pid: int, title: str, options: List[dict], callback: Callable, ai_value=None, allow_skip: bool = False) -> None:
    """options: [{"value", "label", "card_id"?}]. callback(value) -> None. value 'skip' when skipped."""
    if not options:
        return
    opts = list(options)
    if allow_skip:
        opts.append({"value": "skip", "label": "건너뛰기 / 선택 안 함"})
    if game.players[pid].is_ai:
        callback(ai_value if ai_value is not None else opts[0]["value"])
        return
    game.pending_prompts.append({
        "pid": pid,
        "type": "choose_option",
        "effect": "callback",
        "title": title,
        "options": opts,
        "_callback": callback,
    })


def slot_option(game, owner: int, sl) -> dict:
    return {
        "value": H.slot_key(game.players[owner], sl),
        "label": f"{sl.card_def['name']} (HP {sl.current_hp(game, owner)}/{sl.effective_max_hp(game, owner)})",
        "card_id": sl.card_id,
    }


def ask_slot(game, pid: int, owner: int, title: str, slots: list, callback: Callable, ai_pick=None, allow_skip=False) -> None:
    """Asks player pid to choose one of owner's Pokémon in slots. callback(slot or None)."""
    slots = [s for s in slots if s is not None]
    if not slots:
        return
    p = game.players[owner]

    def cb(v):
        if v == "skip":
            callback(None)
            return
        sl = game._get_slot(owner, v)
        callback(sl)

    ai_val = H.slot_key(p, ai_pick(slots) if ai_pick else slots[0])
    if len(slots) == 1 and not allow_skip:
        callback(slots[0])
        return
    ask(game, pid, title, [slot_option(game, owner, s) for s in slots], cb, ai_val, allow_skip)


def card_options(cards: List[dict]) -> List[dict]:
    seen = {}
    for c in cards:
        if c["card_id"] not in seen:
            seen[c["card_id"]] = {"value": c["uid"], "label": CARDS[c["card_id"]]["name"], "card_id": c["card_id"], "_n": 0}
        seen[c["card_id"]]["_n"] += 1
    res = []
    for o in seen.values():
        if o["_n"] > 1:
            o["label"] += f" ×{o['_n']}"
        o.pop("_n")
        res.append(o)
    return res


def pick_cards(game, pid: int, title: str, pool_fn: Callable[[], List[dict]], n: int, on_pick: Callable[[dict], None],
               ai_rank=None, on_done: Optional[Callable] = None, step: int = 1) -> None:
    """Sequentially lets the player pick up to n cards from a (re-evaluated) pool. Always skippable."""
    pool = pool_fn()
    if n <= 0 or not pool:
        if on_done:
            on_done()
        return
    if game.players[pid].is_ai:
        cnt = 0
        while cnt < n:
            pool = pool_fn()
            if not pool:
                break
            c = max(pool, key=ai_rank) if ai_rank else pool[0]
            on_pick(c)
            cnt += 1
        if on_done:
            on_done()
        return

    def cb(v):
        if v == "skip":
            if on_done:
                on_done()
            return
        cur = pool_fn()
        c = next((x for x in cur if x["uid"] == v), None)
        if c is None:
            vcid = next((o["card_id"] for o in card_options(pool) if o["value"] == v), None)
            c = next((x for x in cur if x["card_id"] == vcid), None)
        if c is not None:
            on_pick(c)
        pick_cards(game, pid, title, pool_fn, n - 1, on_pick, ai_rank, on_done, step + 1)

    ask(game, pid, f"{title} (최대 {n}장 더)", card_options(pool), cb, allow_skip=True)


def own_slots(game, pid):
    return H.all_slots(game.players[pid])


def take(pile: List[dict], card: dict) -> bool:
    for i, c in enumerate(pile):
        if c["uid"] == card["uid"]:
            pile.pop(i)
            return True
    return False


def log(game, text, kind="trainer"):
    game._log(text, kind)


def end_turn_after(game, pid):
    """'Your turn ends.' - ends the turn once all prompts created by the card are resolved."""
    game._finish_turn_or_wait_prompts(pid)


def is_basic_e(cd, et=None):
    return H.basic_energy_of(cd, et)


def went_second_first_turn(game, pid) -> bool:
    return game.first_player != pid and game.turn_number == 2


# =============================================================================
# Items
# =============================================================================
@handler("Accompanying Flute")
def _accompanying_flute(game, pid, ci, cd):
    opp = game.players[1 - pid]
    if not opp.deck:
        return False, "상대 덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    top = opp.deck[:5]
    basics = [c for c in top if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"]

    def put(c):
        if len(opp.bench) < game.max_bench_size(1 - pid) and take(opp.deck, c):
            opp.bench.append(game.new_slot(c))
            log(game, f"🎶 상대 덱의 [{CARDS[c['card_id']]['name']}]을(를) 상대 벤치로 내보냈습니다.")

    def done():
        game.rng.shuffle(opp.deck)

    pick_cards(game, pid, "🎶 향연피리: 상대 벤치로 내보낼 기본 포켓몬",
               lambda: [c for c in basics if any(x["uid"] == c["uid"] for x in opp.deck)],
               game.max_bench_size(1 - pid) - len(opp.bench), put,
               ai_rank=lambda c: -(CARDS[c["card_id"]].get("hp") or 0), on_done=done)
    return True, "향연피리 사용"


@handler("Arven's Sandwich")
def _arvens_sandwich(game, pid, ci, cd):
    p = game.players[pid]
    if not p.active or p.active.damage <= 0:
        return False, "배틀 포켓몬이 데미지를 받지 않았습니다."
    game._consume_trainer_card(pid, ci, cd)
    amt = 100 if p.active.card_def.get("owner") == "Arven" else 30
    h = H.heal_slot(game, pid, p.active, amt)
    log(game, f"🥪 [페퍼의 샌드위치] 배틀 포켓몬 HP {h} 회복!")
    return True, "회복 완료"


@handler("Awakening Drum")
def _awakening_drum(game, pid, ci, cd):
    p = game.players[pid]
    n = sum(1 for s in own_slots(game, pid) if s.card_def.get("is_ancient"))
    if n == 0 or not p.deck:
        return False, "필드에 고대 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    d = game._draw_cards(pid, n)
    log(game, f"🥁 [각성의 드럼] {d}장 드로우!")
    return True, f"{d}장 드로우"


@handler("Blowtorch")
def _blowtorch(game, pid, ci, cd):
    p, opp = game.players[pid], game.players[1 - pid]
    fires = [c for c in p.hand if c["card_id"] == "energy-fire"]
    targets = []
    for s in H.all_slots(opp):
        key = H.slot_key(opp, s)
        if s.attached_tool:
            targets.append({"value": f"tool|{key}", "label": f"{s.card_def['name']}의 도구 [{CARDS[s.attached_tool['card_id']]['name']}]"})
        for e in s.attached_energies:
            if CARDS[e["card_id"]].get("subtype") == "special":
                targets.append({"value": f"energy|{key}|{e['uid']}", "label": f"{s.card_def['name']}의 [{CARDS[e['card_id']]['name']}]"})
    if game.stadium:
        targets.append({"value": "stadium", "label": f"스타디움 [{CARDS[game.stadium['card']['card_id']]['name']}]"})
    if not fires:
        return False, "패에서 트래쉬할 기본 불꽃 에너지가 없습니다."
    if not targets:
        return False, "트래쉬할 대상이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    take(p.hand, fires[0])
    p.discard.append(fires[0])

    def cb(v):
        if v == "stadium":
            game.discard_stadium()
            log(game, "🔥 [히트 버너] 스타디움을 트래쉬했습니다.")
            return
        parts = v.split("|")
        sl = game._get_slot(1 - pid, parts[1])
        if sl is None or H.trainer_effects_blocked(game, pid, sl, "item"):
            return
        if parts[0] == "tool" and sl.attached_tool:
            opp.discard.append(sl.attached_tool)
            sl.attached_tool = None
        elif parts[0] == "energy":
            e = next((x for x in sl.attached_energies if x["uid"] == parts[2]), None)
            if e:
                sl.attached_energies.remove(e)
                opp.discard.append(e)
        log(game, "🔥 [히트 버너] 상대의 카드를 트래쉬했습니다.")

    ask(game, pid, "🔥 히트 버너: 트래쉬할 카드 선택", targets, cb)
    return True, "히트 버너 사용"


@handler("Boxed Order")
def _boxed_order(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c["category"] == "trainer" and c.get("subtype") == "item", 2, "📦 주문박스: 패로 가져올 아이템")
    log(game, "📦 [주문박스] 사용! 이 차례가 끝납니다.")
    end_turn_after(game, pid)
    return True, "주문박스 사용"


@handler("Call Bell")
def _call_bell(game, pid, ci, cd):
    if not went_second_first_turn(game, pid):
        return False, "후공 플레이어의 첫 번째 차례에만 사용할 수 있습니다."
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c.get("subtype") == "supporter", 1, "🔔 호출벨: 패로 가져올 서포터")
    return True, "호출벨 사용"


@handler("Chill Teaser Toy")
def _chill_teaser(game, pid, ci, cd):
    opp = game.players[1 - pid]
    if not went_second_first_turn(game, pid):
        return False, "후공 플레이어의 첫 번째 차례에만 사용할 수 있습니다."
    pool = [s for s in H.all_slots(opp) if s.attached_energies and not H.trainer_effects_blocked(game, pid, s, "item")]
    if not pool:
        return False, "상대 포켓몬에게 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl and sl.attached_energies:
            e = sl.attached_energies.pop(0)
            opp.hand.append(e)
            log(game, f"🧸 상대 [{sl.card_def['name']}]의 에너지를 상대 패로 되돌렸습니다.")

    ask_slot(game, pid, 1 - pid, "🧸 장난감캐처: 에너지를 되돌릴 상대 포켓몬", pool, cb,
             ai_pick=lambda ss: max(ss, key=lambda s: len(s.attached_energies)))
    return True, "장난감캐처 사용"


@handler("Dark Bell")
def _dark_bell(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    for i in (0, 1):
        a = game.players[i].active
        if a and not H.is_type(game, a, "Darkness"):
            if i != pid and H.trainer_effects_blocked(game, pid, a, "item"):
                continue
            a.try_apply_status(game, i, "confused")
    log(game, "🔔 [다크벨] 악타입이 아닌 양쪽 배틀 포켓몬이 혼란 상태가 되었습니다!")
    return True, "다크벨 사용"


@handler("Deduction Kit")
def _deduction_kit(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    top = p.deck[:3]
    names = ", ".join(CARDS[c["card_id"]]["name"] for c in top)

    def cb(v):
        if v == "bottom":
            del p.deck[:len(top)]
            game.rng.shuffle(top)
            p.deck.extend(top)
            log(game, "🔍 [추리세트] 덱 위 3장을 섞어 덱 아래에 놓았습니다.")
        else:
            log(game, "🔍 [추리세트] 덱 위 3장을 확인하고 그대로 두었습니다.")

    ai_v = "bottom" if sum(1 for c in top if CARDS[c["card_id"]]["category"] == "energy") >= 2 else "keep"
    ask(game, pid, f"🔍 추리세트: 덱 위 3장 [{names}]", [
        {"value": "keep", "label": "그대로 덱 위에 둔다"},
        {"value": "bottom", "label": "섞어서 덱 아래에 놓는다"},
    ], cb, ai_v)
    return True, "추리세트 사용"


@handler("Dragon Elixir")
def _dragon_elixir(game, pid, ci, cd):
    a = game.players[pid].active
    if not a or not H.is_type(game, a, "Dragon") or a.damage <= 0:
        return False, "데미지를 받은 드래곤 배틀 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    h = H.heal_slot(game, pid, a, 60)
    log(game, f"🐉 [드래곤엘릭서] HP {h} 회복!")
    return True, "회복 완료"


@handler("Dusk Ball")
def _dusk_ball(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    bottom = p.deck[-7:]
    pool = [c for c in bottom if CARDS[c["card_id"]]["category"] == "pokemon"]

    def pick(c):
        if take(p.deck, c):
            p.hand.append(c)
            log(game, f"🌑 [다크볼] [{CARDS[c['card_id']]['name']}]을(를) 패로 가져왔습니다.")

    pick_cards(game, pid, "🌑 다크볼: 덱 아래 7장 중 가져올 포켓몬", lambda: [c for c in pool if c in p.deck], 1, pick,
               ai_rank=lambda c: CARDS[c["card_id"]].get("hp") or 0, on_done=lambda: game.rng.shuffle(p.deck))
    return True, "다크볼 사용"


@handler("Energy Coin")
def _energy_coin(game, pid, ci, cd):
    p = game.players[pid]
    game._consume_trainer_card(pid, ci, cd)
    if not (game._flip_coin() and game._flip_coin()):
        log(game, "🪙 [에너지 코인] 둘 다 앞면이 아니었습니다.")
        return True, "실패"
    pool = [c for c in p.deck if is_basic_e(CARDS[c["card_id"]])]
    if not pool:
        game.rng.shuffle(p.deck)
        return True, "대상 없음"

    def pick(c):
        def to(sl):
            if sl and take(p.deck, c):
                sl.attached_energies.append(c)
                log(game, f"🪙 [에너지 코인] [{sl.card_def['name']}]에게 [{CARDS[c['card_id']]['name']}] 부착!")
            game.rng.shuffle(p.deck)
        ask_slot(game, pid, pid, "🪙 에너지를 붙일 내 포켓몬", own_slots(game, pid), to)

    pick_cards(game, pid, "🪙 에너지 코인: 붙일 기본 에너지", lambda: pool, 1, pick)
    return True, "에너지 코인 성공"


@handler("Energy Search")
def _energy_search(game, pid, ci, cd):
    if not game.players[pid].deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: is_basic_e(c), 1, "⚡ 에너지 전송: 패로 가져올 기본 에너지")
    return True, "에너지 전송"


@handler("Energy Swatter")
def _energy_swatter(game, pid, ci, cd):
    opp = game.players[1 - pid]
    game._consume_trainer_card(pid, ci, cd)
    pool = [c for c in opp.hand if CARDS[c["card_id"]]["category"] == "energy"]
    log(game, f"🔨 상대 패 공개: {', '.join(CARDS[c['card_id']]['name'] for c in opp.hand) or '없음'}")
    if not pool:
        return True, "상대 패에 에너지 없음"

    def pick(c):
        if take(opp.hand, c):
            opp.deck.append(c)
            log(game, f"🔨 [에너지 해머] 상대의 [{CARDS[c['card_id']]['name']}]을(를) 상대 덱 아래로 보냈습니다.")

    pick_cards(game, pid, "🔨 에너지 해머: 상대 덱 아래로 보낼 에너지", lambda: [c for c in pool if c in opp.hand], 1, pick)
    return True, "에너지 해머 사용"


@handler("Great Haul Net")
def _great_haul_net(game, pid, ci, cd):
    p = game.players[pid]
    wp = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("type") == "Water"]
    we = [c for c in p.discard if c["card_id"] == "energy-water"]
    if not wp and not we:
        return False, "트래쉬에 물 포켓몬/기본 물 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(v):
        moved = []
        if v in ("pokemon", "both"):
            moved += wp[:3]
        if v in ("energy", "both"):
            moved += we[:3]
        for c in moved:
            take(p.discard, c)
            p.deck.append(c)
        game.rng.shuffle(p.deck)
        log(game, f"🎣 [대어 뜰채] 트래쉬의 카드 {len(moved)}장을 덱으로 되돌렸습니다.")

    ask(game, pid, "🎣 대어 뜰채: 효과 선택", [
        {"value": "both", "label": "둘 다 (물 포켓몬 3장 + 기본 물 에너지 3장)"},
        {"value": "pokemon", "label": "물 포켓몬 최대 3장"},
        {"value": "energy", "label": "기본 물 에너지 최대 3장"},
    ], cb, "both")
    return True, "대어 뜰채 사용"


def queue_discard_to(game, pid: int, keep: int, title: str) -> None:
    p = game.players[pid]
    n = len(p.hand) - keep
    if n <= 0:
        return
    if p.is_ai:
        ranked = sorted(p.hand, key=lambda c: (CARDS[c["card_id"]]["category"] == "pokemon", CARDS[c["card_id"]].get("subtype") == "supporter"))
        disc = ranked[:n]
        uids = {c["uid"] for c in disc}
        p.hand = [c for c in p.hand if c["uid"] not in uids]
        p.discard.extend(disc)
        log(game, f"🗑️ {p.name} 님이 패에서 {n}장을 트래쉬했습니다.")
        return
    game.pending_prompts.append({
        "pid": pid,
        "type": "discard_hand_cards",
        "effect": "trim_hand",
        "count": n,
        "title": title.format(n=n),
        "options": [{"uid": c["uid"], "card_id": c["card_id"], "name": CARDS[c["card_id"]]["name"]} for c in p.hand],
    })


@handler("Hand Trimmer")
def _hand_trimmer(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    queue_discard_to(game, 1 - pid, 5, "✂️ 핸드 트리머: 패가 5장이 되도록 {n}장을 트래쉬하세요")
    queue_discard_to(game, pid, 5, "✂️ 핸드 트리머: 패가 5장이 되도록 {n}장을 트래쉬하세요")
    return True, "핸드 트리머 사용"


@handler("Hole-Digging Shovel")
def _shovel(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    milled = p.deck[:2]
    del p.deck[:2]
    p.discard.extend(milled)
    log(game, f"⛏️ [구멍파기삽] 덱 위 {len(milled)}장을 트래쉬했습니다.")
    return True, "구멍파기삽"


@handler("Hop's Bag")
def _hops_bag(game, pid, ci, cd):
    p = game.players[pid]
    if len(p.bench) >= game.max_bench_size(pid):
        return False, "벤치가 가득 찼습니다."
    game._consume_trainer_card(pid, ci, cd)
    game.queue_bench_search(pid, lambda c: c.get("owner") == "Hop", 2, "🎒 호브의 가방: 벤치로 내보낼 호브의 기본 포켓몬")
    return True, "호브의 가방"


@handler("Iron Defender")
def _iron_defender(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    H.add_player_effect(game, pid, "team_take_less", game.turn_number + 1, game.turn_number + 1, amount=30, type="Metal")
    log(game, "🛡️ [아이언 디펜드업] 다음 상대 차례에 내 강철 포켓몬이 받는 데미지 -30!")
    return True, "아이언 디펜드업"


@handler("Jumbo Ice Cream")
def _jumbo_ice(game, pid, ci, cd):
    a = game.players[pid].active
    if not a or len(a.attached_energies) < 3 or a.damage <= 0:
        return False, "에너지가 3개 이상 붙은 데미지를 받은 배틀 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    h = H.heal_slot(game, pid, a, 80)
    log(game, f"🍦 [점보 아이스] HP {h} 회복!")
    return True, "회복 완료"


@handler("Love Ball")
def _love_ball(game, pid, ci, cd):
    p, opp = game.players[pid], game.players[1 - pid]
    names = {s.card_def["en_name"] for s in H.all_slots(opp)}
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c["en_name"] in names, 1, "💕 러브볼: 패로 가져올 포켓몬")
    return True, "러브볼"


@handler("Lumiose Galette")
def _galette(game, pid, ci, cd):
    a = game.players[pid].active
    if not a:
        return False, "배틀 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    H.heal_slot(game, pid, a, 20)
    if a.statuses:
        a.statuses.pop(0)
    log(game, "🥞 [미르갈레트] HP 20 회복 + 특수 상태 1개 회복!")
    return True, "미르갈레트"


@handler("Meddling Memo")
def _meddling_memo(game, pid, ci, cd):
    opp = game.players[1 - pid]
    game._consume_trainer_card(pid, ci, cd)
    n = len(opp.hand)
    game.rng.shuffle(opp.hand)
    opp.deck.extend(opp.hand)
    opp.hand = []
    if n:
        game._draw_cards(1 - pid, n)
    log(game, f"📝 [참견쟁이메모] 상대가 패 {n}장을 덱 아래에 놓고 {n}장을 뽑았습니다.")
    return True, "참견쟁이메모"


@handler("Mega Signal")
def _mega_signal(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c.get("is_mega"), 1, "📡 메가시그널: 패로 가져올 메가진화 포켓몬 ex")
    return True, "메가시그널"


@handler("Megaton Blower")
def _megaton_blower(game, pid, ci, cd):
    opp = game.players[1 - pid]
    game._consume_trainer_card(pid, ci, cd)
    cnt = 0
    for s in H.all_slots(opp):
        if H.trainer_effects_blocked(game, pid, s, "item"):
            continue
        if s.attached_tool:
            opp.discard.append(s.attached_tool)
            s.attached_tool = None
            cnt += 1
        sp = [e for e in s.attached_energies if CARDS[e["card_id"]].get("subtype") == "special"]
        for e in sp:
            s.attached_energies.remove(e)
            opp.discard.append(e)
            cnt += 1
    if game.stadium:
        game.discard_stadium()
    log(game, f"🌪️ [메가톤 블로어] 상대의 도구/특수 에너지 {cnt}장과 스타디움을 트래쉬했습니다!")
    return True, "메가톤 블로어"


@handler("Miracle Headset")
def _miracle_headset(game, pid, ci, cd):
    p = game.players[pid]
    if not any(CARDS[c["card_id"]].get("subtype") == "supporter" for c in p.discard):
        return False, "트래쉬에 서포터가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def pick(c):
        if take(p.discard, c):
            p.hand.append(c)
            log(game, f"🎧 [미라클인터컴] [{CARDS[c['card_id']]['name']}] 회수")

    pick_cards(game, pid, "🎧 미라클인터컴: 패로 가져올 서포터",
               lambda: [c for c in p.discard if CARDS[c["card_id"]].get("subtype") == "supporter"], 2, pick)
    return True, "미라클인터컴"


def _swap_pokemon_card(game, pid, sl, new_card: dict, old_dest: List[dict]) -> None:
    old_top = sl.stack[-1]
    sl.stack[-1] = dict(new_card)
    sl.uid, sl.card_id = new_card["uid"], new_card["card_id"]
    old_dest.append(old_top)


@handler("Ogre's Mask")
def _ogres_mask(game, pid, ci, cd):
    p = game.players[pid]
    disc = [c for c in p.discard if CARDS[c["card_id"]].get("is_ex") and "Ogerpon" in CARDS[c["card_id"]]["en_name"]]
    inplay = [s for s in own_slots(game, pid) if s.card_def.get("is_ex") and "Ogerpon" in s.card_def["en_name"]]
    if not disc or not inplay:
        return False, "트래쉬와 필드에 '오거폰' 포켓몬 ex가 모두 있어야 합니다."
    game._consume_trainer_card(pid, ci, cd)

    def pick(c):
        def to(sl):
            if sl and take(p.discard, c):
                _swap_pokemon_card(game, pid, sl, c, p.discard)
                log(game, f"👺 [도깨비의 가면] [{sl.card_def['name']}](으)로 바꿨습니다!")
        ask_slot(game, pid, pid, "👺 바꿀 필드의 오거폰 ex", inplay, to)

    pick_cards(game, pid, "👺 도깨비의 가면: 트래쉬의 오거폰 ex", lambda: disc, 1, pick)
    return True, "도깨비의 가면"


@handler("Poké Ball")
def _poke_ball(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    if not game._flip_coin():
        log(game, "🪙 [몬스터볼] 동전 뒷면!")
        return True, "동전 뒷면"
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon", 1, "🔴 몬스터볼: 패로 가져올 포켓몬")
    return True, "몬스터볼 성공"


def _heal_one(game, pid, ci, cd, amt, title, pred=None, after=None):
    pool = [s for s in own_slots(game, pid) if s.damage > 0 and (pred is None or pred(s))]
    if not pool:
        return False, "회복할 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl:
            h = H.heal_slot(game, pid, sl, amt)
            log(game, f"💖 [{cd['name']}] [{sl.card_def['name']}] HP {h} 회복!")
            if after:
                after(sl, h)

    ask_slot(game, pid, pid, title, pool, cb, ai_pick=lambda ss: max(ss, key=lambda s: s.damage))
    return True, "회복 대상 선택"


@handler("Potion")
def _potion(game, pid, ci, cd):
    return _heal_one(game, pid, ci, cd, 30, "💖 상처약: HP 30 회복할 포켓몬")


@handler("Super Potion")
def _super_potion(game, pid, ci, cd):
    p = game.players[pid]

    def after(sl, h):
        if h > 0 and sl.attached_energies:
            e = sl.attached_energies.pop(0)
            p.discard.append(e)

    return _heal_one(game, pid, ci, cd, 60, "💖 좋은상처약: HP 60 회복할 포켓몬", after=after)


@handler("Reboot Pod")
def _reboot_pod(game, pid, ci, cd):
    p = game.players[pid]
    fut = [s for s in own_slots(game, pid) if s.card_def.get("is_future")]
    if not fut or not any(is_basic_e(CARDS[c["card_id"]]) for c in p.discard):
        return False, "미래 포켓몬 또는 트래쉬의 기본 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    for s in fut:
        e = next((c for c in p.discard if is_basic_e(CARDS[c["card_id"]])), None)
        if not e:
            break
        take(p.discard, e)
        s.attached_energies.append(e)
    log(game, "🔋 [리부트 포드] 미래 포켓몬들에게 트래쉬의 기본 에너지를 붙였습니다!")
    return True, "리부트 포드"


@handler("Redeemable Ticket")
def _redeemable_ticket(game, pid, ci, cd):
    p = game.players[pid]
    game._consume_trainer_card(pid, ci, cd)
    idx = [i for i, c in enumerate(p.prizes) if c is not None]
    cards = [p.prizes[i] for i in idx]
    game.rng.shuffle(cards)
    p.deck.extend(cards)
    for i in idx:
        p.prizes[i] = p.deck.pop(0) if p.deck else None
    log(game, f"🎫 [교환 티켓] 프라이즈 {len(idx)}장을 새로 놓았습니다.")
    return True, "교환 티켓"


@handler("Repel")
def _repel(game, pid, ci, cd):
    opp = game.players[1 - pid]
    if not opp.bench:
        return False, "상대 벤치에 포켓몬이 없습니다."
    if opp.active and H.trainer_effects_blocked(game, pid, opp.active, "item"):
        return False, "상대 배틀 포켓몬이 효과를 받지 않습니다."
    game._consume_trainer_card(pid, ci, cd)
    switch_out_opponent(game, pid)
    return True, "벌레회피스프레이"


def switch_out_opponent(game, pid):
    """'Switch out your opponent's Active Pokémon to the Bench. (Your opponent chooses the new Active Pokémon.)'"""
    opid = 1 - pid
    op = game.players[opid]
    if not op.bench:
        return

    def cb(sl):
        if sl and sl in op.bench:
            game.switch_active_with_bench(opid, op.bench.index(sl))
            log(game, f"🔄 상대가 [{sl.card_def['name']}]을(를) 배틀필드로 내보냈습니다.")

    ask_slot(game, opid, opid, "🔄 상대 효과: 배틀필드로 내보낼 벤치 포켓몬을 선택하세요", list(op.bench), cb,
             ai_pick=lambda ss: max(ss, key=lambda s: s.current_hp(game, opid)))


@handler("Roto-Stick")
def _roto_stick(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    top = p.deck[:4]

    def pick(c):
        if take(p.deck, c):
            p.hand.append(c)

    pick_cards(game, pid, "📻 로토무스틱: 패로 가져올 서포터",
               lambda: [c for c in top if c in p.deck and CARDS[c["card_id"]].get("subtype") == "supporter"], 4, pick,
               on_done=lambda: game.rng.shuffle(p.deck))
    return True, "로토무스틱"


@handler("Sacred Ash")
def _sacred_ash(game, pid, ci, cd):
    p = game.players[pid]
    pool = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "pokemon"]
    if not pool:
        return False, "트래쉬에 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def pick(c):
        if take(p.discard, c):
            p.deck.append(c)

    pick_cards(game, pid, "🔥 성스러운분말: 덱으로 되돌릴 포켓몬",
               lambda: [c for c in p.discard if CARDS[c["card_id"]]["category"] == "pokemon"], 5, pick,
               ai_rank=lambda c: CARDS[c["card_id"]].get("hp") or 0, on_done=lambda: game.rng.shuffle(p.deck))
    return True, "성스러운분말"


@handler("Special Red Card")
def _special_red_card(game, pid, ci, cd):
    opp = game.players[1 - pid]
    if game.remaining_prizes_count(1 - pid) > 3:
        return False, "상대의 남은 프라이즈가 3장 이하일 때만 사용할 수 있습니다."
    game._consume_trainer_card(pid, ci, cd)
    n = len(opp.hand)
    game.rng.shuffle(opp.hand)
    opp.deck.extend(opp.hand)
    opp.hand = []
    if n:
        game._draw_cards(1 - pid, 3)
    log(game, "🟥 [스페셜 레드카드] 상대는 패를 덱 아래에 놓고 3장을 뽑았습니다.")
    return True, "스페셜 레드카드"


@handler("Strange Timepiece")
def _strange_timepiece(game, pid, ci, cd):
    p = game.players[pid]
    pool = [s for s in own_slots(game, pid) if len(s.stack) >= 2 and H.is_type(game, s, "Psychic")]
    if not pool:
        return False, "진화한 초 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if not sl:
            return
        cnt = 0
        while len(sl.stack) >= 2:
            top = sl.stack.pop()
            p.hand.append(top)
            cnt += 1
        sl.uid, sl.card_id = sl.stack[-1]["uid"], sl.stack[-1]["card_id"]
        sl.entered_turn = game.turn_number
        sl.clear_combat_effects()
        log(game, f"⏰ [괴상한 시계] 진화 카드 {cnt}장을 패로 되돌려 [{sl.card_def['name']}](으)로 퇴화했습니다.")

    ask_slot(game, pid, pid, "⏰ 괴상한 시계: 퇴화시킬 초 포켓몬", pool, cb)
    return True, "괴상한 시계"


@handler("TM Machine")
def _tm_machine(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c.get("subtype") == "tool" and "Technical Machine" in c["en_name"], 3, "💿 기술머신 머신: 패로 가져올 기술머신")
    return True, "기술머신 머신"


@handler("Tasty Rice Ball")
def _rice_ball(game, pid, ci, cd):
    p = game.players[pid]
    a = p.active
    if not a or a.damage <= 0:
        return False, "배틀 포켓몬이 데미지를 받지 않았습니다."
    n = sum(1 for c in p.discard if CARDS[c["card_id"]]["en_name"] == "Tasty Rice Ball")
    game._consume_trainer_card(pid, ci, cd)
    h = H.heal_slot(game, pid, a, 30 + 30 * n)
    log(game, f"🍙 [맛있는 주먹밥] HP {h} 회복!")
    return True, "회복 완료"


@handler("Team Rocket's Bother-Bot")
def _bother_bot(game, pid, ci, cd):
    opp = game.players[1 - pid]
    prize_idx = [i for i, c in enumerate(opp.prizes) if c is not None]
    if not prize_idx or not opp.hand:
        return False, "상대 패나 프라이즈가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    pi = prize_idx[0]
    prize = opp.prizes[pi]
    hc = opp.hand[game.rng.randrange(len(opp.hand))]

    def cb(v):
        if v == "swap":
            take(opp.hand, hc)
            opp.hand.append(prize)
            opp.prizes[pi] = hc
            log(game, f"🤖 [로켓단의 방해로봇] 상대 프라이즈 [{CARDS[prize['card_id']]['name']}]와(과) 패의 [{CARDS[hc['card_id']]['name']}]을(를) 바꿨습니다!")
        else:
            log(game, f"🤖 [로켓단의 방해로봇] 프라이즈 [{CARDS[prize['card_id']]['name']}], 패 [{CARDS[hc['card_id']]['name']}] 확인")

    better = CARDS[hc["card_id"]]["category"] == "trainer" or CARDS[hc["card_id"]].get("is_ex")
    ask(game, pid, f"🤖 상대 프라이즈 [{CARDS[prize['card_id']]['name']}] ↔ 패 [{CARDS[hc['card_id']]['name']}]", [
        {"value": "swap", "label": "두 카드를 바꾼다"}, {"value": "keep", "label": "바꾸지 않는다"}], cb, "swap" if better else "keep")
    return True, "방해로봇"


@handler("Team Rocket's Great Ball")
def _tr_great_ball(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    if game._flip_coin():
        game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c.get("owner") == "Team Rocket" and c.get("stage") != "basic", 1,
                               "🚀 앞면! 패로 가져올 로켓단의 진화 포켓몬")
    else:
        game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c.get("owner") == "Team Rocket" and c.get("stage") == "basic", 1,
                               "🚀 뒷면! 패로 가져올 로켓단의 기본 포켓몬")
    return True, "로켓단의 슈퍼볼"


@handler("Team Rocket's Transceiver")
def _tr_transceiver(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c.get("subtype") == "supporter" and "Team Rocket" in c["en_name"], 1, "📡 로켓단의 리시버: 패로 가져올 서포터")
    return True, "로켓단의 리시버"


@handler("Team Rocket's Venture Bomb")
def _venture_bomb(game, pid, ci, cd):
    p, opp = game.players[pid], game.players[1 - pid]
    game._consume_trainer_card(pid, ci, cd)
    if game._flip_coin():
        def cb(sl):
            if sl and not H.trainer_effects_blocked(game, pid, sl, "item"):
                if not (sl is not opp.active and game.active_stadium_en_name() == "Battle Cage"):
                    sl.damage += 20
                    log(game, f"💣 앞면! 상대 [{sl.card_def['name']}]에게 데미지 카운터 2개!")
        ask_slot(game, pid, 1 - pid, "💣 데미지 카운터 2개를 올릴 상대 포켓몬", H.all_slots(opp), cb,
                 ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)))
    elif p.active:
        p.active.damage += 20
        log(game, "💣 뒷면! 내 배틀 포켓몬에 데미지 카운터 2개...")
    return True, "로켓단의 폭탄"


@handler("Transformation Tome")
def _transformation_tome(game, pid, ci, cd):
    p = game.players[pid]
    other = next((c for c in p.hand if c["uid"] != ci["uid"] and CARDS[c["card_id"]]["en_name"] == "Transformation Tome"), None)
    if other is None:
        return False, "[변신 서적] 2장을 동시에 사용해야 합니다."
    disc = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"]
    inplay = [s for s in own_slots(game, pid) if s.card_def.get("stage") == "basic" and len(s.stack) == 1]
    if not disc or not inplay:
        return False, "트래쉬와 필드에 기본 포켓몬이 필요합니다."
    game._consume_trainer_card(pid, ci, cd)
    game._consume_trainer_card(pid, other, cd)

    def pick(c):
        def to(sl):
            if sl and take(p.discard, c):
                _swap_pokemon_card(game, pid, sl, c, p.discard)
                log(game, f"📖 [변신 서적] [{sl.card_def['name']}](으)로 바꿨습니다!")
        ask_slot(game, pid, pid, "📖 바꿀 필드의 기본 포켓몬", inplay, to)

    pick_cards(game, pid, "📖 변신 서적: 트래쉬의 기본 포켓몬", lambda: disc, 1, pick,
               ai_rank=lambda c: CARDS[c["card_id"]].get("hp") or 0)
    return True, "변신 서적"


@handler("Wondrous Patch")
def _wondrous_patch(game, pid, ci, cd):
    p = game.players[pid]
    pool = [s for s in p.bench if H.is_type(game, s, "Psychic")]
    e = next((c for c in p.discard if c["card_id"] == "energy-psychic"), None)
    if not pool or not e:
        return False, "벤치의 초 포켓몬 또는 트래쉬의 기본 초 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl and take(p.discard, e):
            sl.attached_energies.append(e)
            log(game, f"✨ [원더패치] [{sl.card_def['name']}]에게 기본 초 에너지 부착!")

    ask_slot(game, pid, pid, "✨ 원더패치: 에너지를 붙일 벤치의 초 포켓몬", pool, cb)
    return True, "원더패치"


# =============================================================================
# Supporters
# =============================================================================
def _switch_own(game, pid, title, after=None, pred=None):
    p = game.players[pid]
    pool = [b for b in p.bench if pred is None or pred(b)]

    def cb(sl):
        if sl and sl in p.bench:
            old = p.active
            game.switch_active_with_bench(pid, p.bench.index(sl))
            log(game, f"🔄 [{sl.card_def['name']}] 배틀필드로 교체!")
            if after:
                after(old, sl)

    ask_slot(game, pid, pid, title, pool, cb,
             ai_pick=lambda ss: max(ss, key=lambda s: (len(s.attached_energies), s.current_hp(game, pid))))


@handler("AZ's Tranquility")
def _az(game, pid, ci, cd):
    if not game.players[pid].bench:
        return False, "벤치에 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def after(old, new):
        if old and old.card_def.get("is_ex"):
            H.heal_slot(game, pid, old, 80)

    _switch_own(game, pid, "🔄 AZ의 평온: 교체할 벤치 포켓몬", after)
    return True, "AZ의 평온"


@handler("Aarune")
def _aarune(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c.get("subtype") in ("supporter", "stadium"), 3, "📚 성한: 패로 가져올 서포터/스타디움")
    return True, "성한"


@handler("Acerola's Mischief")
def _acerola(game, pid, ci, cd):
    if game.remaining_prizes_count(1 - pid) > 2:
        return False, "상대의 남은 프라이즈가 2장 이하일 때만 사용할 수 있습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl:
            H.add_slot_effect(game, sl, "prevent", game.turn_number + 1, game.turn_number + 1, cond="from_ex", effects=True)
            log(game, f"👻 [아세로라의 장난] 다음 상대 차례에 [{sl.card_def['name']}]은(는) 포켓몬 ex의 기술을 받지 않습니다!")

    ask_slot(game, pid, pid, "👻 아세로라의 장난: 보호할 내 포켓몬", own_slots(game, pid), cb,
             ai_pick=lambda ss: game.players[pid].active or ss[0])
    return True, "아세로라의 장난"


@handler("Amarys")
def _amarys(game, pid, ci, cd):
    if not game.players[pid].deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    d = game._draw_cards(pid, 4)
    H.add_player_effect(game, pid, "amarys", game.turn_number, game.turn_number)
    log(game, f"🎤 [네리네] {d}장 드로우! (차례 종료 시 패가 5장 이상이면 모두 트래쉬)")
    return True, f"{d}장 드로우"


@handler("Anthea & Concordia")
def _anthea(game, pid, ci, cd):
    need = {"N's Darmanitan", "N's Zoroark ex", "N's Vanilluxe", "N's Klinklang", "N's Reshiram", "N's Zekrom"}
    have = {s.card_def["en_name"] for s in own_slots(game, pid)}
    if not need.issubset(have):
        return False, "N의 불비달마·조로아크ex·바닐리치·기기기어르·레시라무·제크로무가 모두 필드에 있어야 합니다."
    game._consume_trainer_card(pid, ci, cd)
    game.anthea_active = True
    log(game, "👑 [사랑의 여신과 평화의 여신] 이번 차례 N의 포켓몬으로 기절시키면 프라이즈 +3!")
    return True, "발동"


@handler("Bianca's Devotion")
def _bianca(game, pid, ci, cd):
    pool = [s for s in own_slots(game, pid) if s.damage > 0 and s.current_hp(game, pid) <= 30]
    if not pool:
        return False, "남은 HP가 30 이하인 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl:
            H.heal_slot(game, pid, sl, None)
            log(game, f"💝 [벨의 진심] [{sl.card_def['name']}]의 HP를 모두 회복!")

    ask_slot(game, pid, pid, "💝 벨의 진심: 회복할 포켓몬", pool, cb)
    return True, "벨의 진심"


@handler("Billy & O'Nare")
def _billy(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    d = game._draw_cards(pid, 2)
    if len(p.hand) >= 10:
        d += game._draw_cards(pid, 2)
    log(game, f"🃏 [빌리오&나리아] {d}장 드로우")
    return True, f"{d}장 드로우"


def _discard_other_then(game, pid, ci, cd, title, then):
    p = game.players[pid]
    others = [c for c in p.hand if c["uid"] != ci["uid"]]
    if not others:
        return False, "패에서 트래쉬할 다른 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def pick(c):
        if take(p.hand, c):
            p.discard.append(c)
        then()

    if p.is_ai:
        ranked = sorted(others, key=lambda c: (CARDS[c["card_id"]].get("subtype") == "supporter", CARDS[c["card_id"]]["category"] == "pokemon"))
        pick(ranked[0])
    else:
        ask(game, pid, title, card_options(others), lambda v: pick(next((c for c in p.hand if c["uid"] == v), None) or
                                                                   next(c for c in p.hand if c["card_id"] == next(o["card_id"] for o in card_options(others) if o["value"] == v))))
    return True, cd["name"]


@handler("Canari")
def _canari(game, pid, ci, cd):
    return _discard_other_then(game, pid, ci, cd, "⚡ 카나리: 패에서 트래쉬할 카드", lambda: game.queue_deck_search(
        pid, lambda c: c["category"] == "pokemon" and c.get("type") == "Lightning", 4, "⚡ 카나리: 패로 가져올 번개 포켓몬"))


@handler("Morty's Conviction")
def _morty(game, pid, ci, cd):
    opp = game.players[1 - pid]

    def then():
        d = game._draw_cards(pid, len(opp.bench))
        log(game, f"👁️ [유빈의 확신] {d}장 드로우")

    return _discard_other_then(game, pid, ci, cd, "👁️ 유빈의 확신: 패에서 트래쉬할 카드", then)


@handler("Caretaker")
def _caretaker(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    to_deck = game.active_stadium_en_name() == "Community Center"
    game._consume_trainer_card(pid, ci, cd, to_discard=not to_deck)
    d = game._draw_cards(pid, 2)
    if to_deck and d:
        p.deck.append(ci)
        game.rng.shuffle(p.deck)
    log(game, f"🧹 [관리인] {d}장 드로우" + (" (공민관 효과로 덱으로 되돌림)" if to_deck else ""))
    return True, f"{d}장 드로우"


@handler("Cassiopeia")
def _cassiopeia(game, pid, ci, cd):
    p = game.players[pid]
    if len(p.hand) != 1:
        return False, "패의 마지막 1장일 때만 사용할 수 있습니다."
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, None, 2, "🌌 카시오페아: 패로 가져올 카드")
    return True, "카시오페아"


def _draw_n(n, label):
    def fn(game, pid, ci, cd):
        if not game.players[pid].deck:
            return False, "덱에 카드가 없습니다."
        game._consume_trainer_card(pid, ci, cd)
        d = game._draw_cards(pid, n)
        log(game, f"📘 [{cd['name']}] {d}장 드로우")
        return True, f"{d}장 드로우"
    return fn


HANDLERS["Cheren"] = _draw_n(3, "")
HANDLERS["Friends in Paldea"] = _draw_n(3, "")
HANDLERS["Urbain"] = _draw_n(3, "")


def _heal_each(game, pid, ci, cd, amt, pred=None, both=False):
    pools = [pid, 1 - pid] if both else [pid]
    targets = [(o, s) for o in pools for s in own_slots(game, o) if s.damage > 0 and (pred is None or pred(s))]
    if not targets:
        return False, "회복할 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    for o, s in targets:
        H.heal_slot(game, o, s, amt)
    log(game, f"💖 [{cd['name']}] 포켓몬들의 HP를 {amt}씩 회복!")
    return True, "회복 완료"


HANDLERS["Clemont's Quick Wit"] = lambda g, pid, ci, cd: _heal_each(g, pid, ci, cd, 60, lambda s: H.is_type(g, s, "Lightning"))
HANDLERS["Fennel"] = lambda g, pid, ci, cd: _heal_each(g, pid, ci, cd, 40)
HANDLERS["Grisham"] = lambda g, pid, ci, cd: _heal_each(g, pid, ci, cd, 50, both=True)


@handler("Cook")
def _cook(game, pid, ci, cd):
    a = game.players[pid].active
    if not a or a.damage <= 0:
        return False, "배틀 포켓몬이 데미지를 받지 않았습니다."
    game._consume_trainer_card(pid, ci, cd)
    h = H.heal_slot(game, pid, a, 70)
    log(game, f"🍳 [쿡] HP {h} 회복!")
    return True, "회복 완료"


@handler("Drasna")
def _drasna(game, pid, ci, cd):
    p = game.players[pid]
    game._consume_trainer_card(pid, ci, cd)
    p.deck.extend(p.hand)
    p.hand = []
    game.rng.shuffle(p.deck)
    n = 8 if game._flip_coin() else 3
    d = game._draw_cards(pid, n)
    log(game, f"🐲 [드라세나] 동전 {'앞면' if n == 8 else '뒷면'}! {d}장 드로우")
    return True, f"{d}장 드로우"


def _top_pick(game, pid, ci, cd, n_top, title, picks: List[Tuple[Callable, int]], rest="shuffle", to="hand"):
    """Look at top n cards, pick per (pred, count) group; rest: shuffle / bottom / discard."""
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    top = list(p.deck[:n_top])
    for c in top:
        take(p.deck, c)
    state = {"top": top}

    def finish():
        left = [c for c in state["top"]]
        if rest == "discard":
            p.discard.extend(left)
        elif rest == "bottom":
            game.rng.shuffle(left)
            p.deck.extend(left)
        else:
            p.deck.extend(left)
            game.rng.shuffle(p.deck)

    def run_group(i):
        if i >= len(picks):
            finish()
            return
        pred, cnt = picks[i]

        def pick(c):
            if take(state["top"], c):
                if to == "bench" and len(p.bench) < game.max_bench_size(pid):
                    p.bench.append(game.new_slot(c))
                else:
                    p.hand.append(c)
                log(game, f"🔎 [{cd['name']}] [{CARDS[c['card_id']]['name']}] 획득")

        pick_cards(game, pid, title, lambda: [c for c in state["top"] if pred(CARDS[c["card_id"]])], cnt, pick,
                   ai_rank=lambda c: (CARDS[c["card_id"]].get("subtype") == "supporter", CARDS[c["card_id"]].get("hp") or 0),
                   on_done=lambda: run_group(i + 1))

    run_group(0)
    return True, cd["name"]


@handler("Drayton")
def _drayton(game, pid, ci, cd):
    return _top_pick(game, pid, ci, cd, 7, "🔎 제빈: 덱 위 7장에서 선택", [
        (lambda c: c["category"] == "pokemon", 1), (lambda c: c["category"] == "trainer", 1)])


@handler("Explorer's Guidance")
def _explorers_guidance(game, pid, ci, cd):
    return _top_pick(game, pid, ci, cd, 6, "🧭 탐험가의 선도: 패로 가져올 카드", [(lambda c: True, 2)], rest="discard")


@handler("Hassel")
def _hassel(game, pid, ci, cd):
    if game.ko_suffered_on_turn.get(pid) != game.turn_number - 1:
        return False, "직전 상대 차례에 내 포켓몬이 기절했을 때만 사용할 수 있습니다."
    return _top_pick(game, pid, ci, cd, 8, "🎨 팔자크: 패로 가져올 카드", [(lambda c: True, 3)])


@handler("Grimsley's Move")
def _grimsley(game, pid, ci, cd):
    p = game.players[pid]
    if game.turn_number <= 2:
        return False, "자신의 첫 번째 차례에는 사용할 수 없습니다."
    if len(p.bench) >= game.max_bench_size(pid):
        return False, "벤치가 가득 찼습니다."
    return _top_pick(game, pid, ci, cd, 7, "♟️ 블래리의 한 수: 벤치로 내보낼 악 포켓몬",
                     [(lambda c: c["category"] == "pokemon" and c.get("stage") == "basic" and c.get("type") == "Darkness", 1)],
                     rest="bottom", to="bench")


@handler("Waitress")
def _waitress(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    top = p.deck[:6]
    pool = [c for c in top if is_basic_e(CARDS[c["card_id"]])]

    def pick(c):
        def to(sl):
            if sl and take(p.deck, c):
                sl.attached_energies.append(c)
                log(game, f"☕ [웨이트리스] [{sl.card_def['name']}]에게 [{CARDS[c['card_id']]['name']}] 부착")
            game.rng.shuffle(p.deck)
        ask_slot(game, pid, pid, "☕ 에너지를 붙일 내 포켓몬", own_slots(game, pid), to)

    pick_cards(game, pid, "☕ 웨이트리스: 덱 위 6장 중 붙일 기본 에너지", lambda: pool, 1, pick,
               on_done=lambda: None if pool else game.rng.shuffle(p.deck))
    return True, "웨이트리스"


@handler("Raifort")
def _raifort(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    top = p.deck[:5]

    def pick(c):
        if take(p.deck, c):
            p.discard.append(c)

    pick_cards(game, pid, "🥕 레포르: 덱 위 5장 중 트래쉬할 카드", lambda: [c for c in top if c in p.deck], 5, pick,
               ai_rank=lambda c: CARDS[c["card_id"]]["category"] == "energy")
    if p.is_ai:
        pass
    return True, "레포르"


@handler("Emcee's Hype")
def _emcee(game, pid, ci, cd):
    if not game.players[pid].deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    n = 4 if game.remaining_prizes_count(1 - pid) <= 3 else 2
    d = game._draw_cards(pid, n)
    log(game, f"🎙️ [MC의 열기] {d}장 드로우")
    return True, f"{d}장 드로우"


@handler("Emma")
def _emma(game, pid, ci, cd):
    opp = game.players[1 - pid]
    game._consume_trainer_card(pid, ci, cd)
    n = sum(1 for c in opp.hand if CARDS[c["card_id"]]["category"] == "pokemon")
    d = game._draw_cards(pid, n)
    log(game, f"🔦 [마티에르] 상대 패의 포켓몬 {n}장 → {d}장 드로우")
    return True, f"{d}장 드로우"


@handler("Eri")
def _eri(game, pid, ci, cd):
    opp = game.players[1 - pid]
    game._consume_trainer_card(pid, ci, cd)
    log(game, f"🥊 상대 패 공개: {', '.join(CARDS[c['card_id']]['name'] for c in opp.hand) or '없음'}")

    def pick(c):
        if take(opp.hand, c):
            opp.discard.append(c)
            log(game, f"🥊 [비파] 상대 패의 [{CARDS[c['card_id']]['name']}] 트래쉬")

    pick_cards(game, pid, "🥊 비파: 트래쉬할 상대 패의 아이템", lambda: [c for c in opp.hand if CARDS[c["card_id"]].get("subtype") == "item"], 2, pick)
    return True, "비파"


@handler("Ethan's Adventure")
def _ethans_adventure(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: (c["category"] == "pokemon" and c.get("owner") == "Ethan") or c["id"] == "energy-fire", 3,
                           "🔥 심향의 모험: 심향의 포켓몬 / 기본 불꽃 에너지")
    return True, "심향의 모험"


@handler("Gladion's Final Battle")
def _gladion(game, pid, ci, cd):
    if len(game.players[pid].hand) != 1:
        return False, "패의 마지막 1장일 때만 사용할 수 있습니다."
    game._consume_trainer_card(pid, ci, cd)
    H.add_player_effect(game, pid, "atk_boost", game.turn_number, game.turn_number, amount=80, non_rulebox=True)
    log(game, "⚔️ [글라디오의 결전] 이번 차례 룰 박스 없는 포켓몬의 기술 +80!")
    return True, "글라디오의 결전"


@handler("Gwynn")
def _gwynn(game, pid, ci, cd):
    p = game.players[pid]
    pool_fn = lambda: [c for c in p.hand if c["uid"] != ci["uid"] and CARDS[c["card_id"]]["category"] == "pokemon" and not H.is_rulebox(CARDS[c["card_id"]])]
    if not pool_fn():
        return False, "패에 룰 박스가 없는 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    state = {"n": 0}

    def pick(c):
        if take(p.hand, c):
            p.discard.append(c)
            state["n"] += 1

    def done():
        d = game._draw_cards(pid, 3 * state["n"])
        log(game, f"🧑‍🌾 [무쿠] 포켓몬 {state['n']}장 트래쉬 → {d}장 드로우")

    pick_cards(game, pid, "🧑‍🌾 무쿠: 트래쉬할 패의 포켓몬", pool_fn, 2, pick, on_done=done)
    return True, "무쿠"


@handler("Harlequin")
def _harlequin(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    for i in (0, 1):
        pl = game.players[i]
        pl.deck.extend(pl.hand)
        pl.hand = []
        game.rng.shuffle(pl.deck)
    heads = game._flip_coin()
    game._draw_cards(pid, 5 if heads else 3)
    game._draw_cards(1 - pid, 3 if heads else 5)
    log(game, f"🤡 [어릿광대] 동전 {'앞면' if heads else '뒷면'}! 나 {5 if heads else 3}장 / 상대 {3 if heads else 5}장")
    return True, "어릿광대"


@handler("Hilda")
def _hilda(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c.get("stage") != "basic", 1, "🧢 투희: 진화 포켓몬")
    game.queue_deck_search(pid, lambda c: c["category"] == "energy", 1, "🧢 투희: 에너지")
    return True, "투희"


@handler("Jacinthe")
def _jacinthe(game, pid, ci, cd):
    return _heal_one(game, pid, ci, cd, 150, "💜 유카리: HP 150 회복할 초 포켓몬", pred=lambda s: H.is_type(game, s, "Psychic"))


@handler("Pokémon Center Lady")
def _pcl(game, pid, ci, cd):
    pool = [s for s in own_slots(game, pid) if s.damage > 0 or s.statuses]
    if not pool:
        return False, "회복할 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl:
            H.heal_slot(game, pid, sl, 60)
            sl.clear_statuses()
            log(game, f"🏥 [포켓몬센터 직원] [{sl.card_def['name']}] HP 60 회복 + 특수 상태 회복")

    ask_slot(game, pid, pid, "🏥 회복할 포켓몬", pool, cb, ai_pick=lambda ss: max(ss, key=lambda s: s.damage))
    return True, "포켓몬센터 직원"


@handler("Jasmine's Gaze")
def _jasmine(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    H.add_player_effect(game, pid, "team_take_less", game.turn_number + 1, game.turn_number + 1, amount=30)
    log(game, "🛡️ [규리의 눈빛] 다음 상대 차례에 내 포켓몬 전원이 받는 데미지 -30!")
    return True, "규리의 눈빛"


@handler("Jett")
def _jett(game, pid, ci, cd):
    opp = game.players[1 - pid]
    n = sum(1 for s in H.all_slots(opp) if s.card_def.get("is_mega"))
    if n == 0:
        return False, "상대 필드에 메가진화 포켓몬 ex가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    d = game._draw_cards(pid, n)
    log(game, f"✈️ [제트] {d}장 드로우")
    return True, f"{d}장 드로우"


@handler("Kofu")
def _kofu(game, pid, ci, cd):
    p = game.players[pid]
    others = [c for c in p.hand if c["uid"] != ci["uid"]]
    if len(others) < 2:
        return False, "패에서 덱 아래로 놓을 카드 2장이 필요합니다."
    game._consume_trainer_card(pid, ci, cd)
    state = {"n": 0}

    def pick(c):
        if take(p.hand, c):
            p.deck.append(c)
            state["n"] += 1

    def done():
        if state["n"] < 2:
            # Must put exactly 2
            for c in list(p.hand)[: 2 - state["n"]]:
                take(p.hand, c)
                p.deck.append(c)
        d = game._draw_cards(pid, 4)
        log(game, f"🍜 [곤포] 2장을 덱 아래에 놓고 {d}장 드로우")

    pick_cards(game, pid, "🍜 곤포: 덱 아래에 놓을 카드", lambda: list(p.hand), 2, pick,
               ai_rank=lambda c: CARDS[c["card_id"]]["category"] == "energy", on_done=done)
    return True, "곤포"


@handler("Larry's Skill")
def _larrys_skill(game, pid, ci, cd):
    p = game.players[pid]
    game._consume_trainer_card(pid, ci, cd)
    p.discard.extend(p.hand)
    p.hand = []
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon", 1, "🍙 청목의 노련함: 포켓몬")
    game.queue_deck_search(pid, lambda c: c.get("subtype") == "supporter", 1, "🍙 청목의 노련함: 서포터")
    game.queue_deck_search(pid, lambda c: is_basic_e(c), 1, "🍙 청목의 노련함: 기본 에너지")
    return True, "청목의 노련함"


@handler("Lisia's Appeal")
def _lisia(game, pid, ci, cd):
    opp = game.players[1 - pid]
    pool = [b for b in opp.bench if b.card_def.get("stage") == "basic" and not H.trainer_effects_blocked(game, pid, b, "supporter")]
    if not pool:
        return False, "상대 벤치에 기본 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl and sl in opp.bench:
            game.switch_active_with_bench(1 - pid, opp.bench.index(sl))
            sl.try_apply_status(game, 1 - pid, "confused")
            log(game, f"💃 [루티아의 어필] 상대 [{sl.card_def['name']}]을(를) 끌어내고 혼란 상태로!")

    ask_slot(game, pid, 1 - pid, "💃 루티아의 어필: 끌어낼 상대 벤치의 기본 포켓몬", pool, cb,
             ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)))
    return True, "루티아의 어필"


@handler("Lt. Surge's Bargain")
def _surge(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)

    def cb(v):
        if v == "yes":
            game.take_prizes_direct(pid, 1)
            if game.phase != "game_over":
                game.take_prizes_direct(1 - pid, 1)
            log(game, "🤝 [마티스의 거래] 상대가 수락! 서로 프라이즈를 1장씩 가져갑니다.")
        else:
            d = game._draw_cards(pid, 4)
            log(game, f"🤝 [마티스의 거래] 상대가 거절! {d}장 드로우")

    ai_v = "yes" if game.remaining_prizes_count(1 - pid) <= game.remaining_prizes_count(pid) else "no"
    ask(game, 1 - pid, "🤝 마티스의 거래: 서로 프라이즈를 1장씩 가져갈까요? (거절하면 상대가 4장 드로우)", [
        {"value": "yes", "label": "수락 (서로 프라이즈 1장)"}, {"value": "no", "label": "거절 (상대 4장 드로우)"}], cb, ai_v)
    return True, "마티스의 거래"


@handler("Lucian")
def _lucian(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    any_cards = False
    for i in (0, 1):
        pl = game.players[i]
        if pl.hand:
            any_cards = True
        game.rng.shuffle(pl.hand)
        pl.deck.extend(pl.hand)
        pl.hand = []
    if any_cards:
        for i in (0, 1):
            game._draw_cards(i, 6 if game._flip_coin() else 3)
    log(game, "📖 [오엽] 양 플레이어가 패를 덱 아래에 놓고 동전 결과에 따라 6장/3장을 뽑았습니다.")
    return True, "오엽"


@handler("N's Plan")
def _ns_plan(game, pid, ci, cd):
    p = game.players[pid]
    if not p.active or not any(b.attached_energies for b in p.bench):
        return False, "벤치 포켓몬에 붙은 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    state = {"n": 0}

    def step():
        if state["n"] >= 2:
            return
        pool = [b for b in p.bench if b.attached_energies]
        if not pool:
            return

        def cb(sl):
            if sl and sl.attached_energies and p.active:
                p.active.attached_energies.append(sl.attached_energies.pop(0))
                state["n"] += 1
                log(game, f"🎲 [N의 시나리오] [{sl.card_def['name']}]의 에너지를 배틀 포켓몬으로 옮겼습니다.")
                step()

        ask_slot(game, pid, pid, f"🎲 N의 시나리오: 에너지를 옮길 벤치 포켓몬 ({state['n'] + 1}/2)", pool, cb,
                 ai_pick=lambda ss: max(ss, key=lambda s: len(s.attached_energies)), allow_skip=True)

    step()
    return True, "N의 시나리오"


@handler("Naveen")
def _naveen(game, pid, ci, cd):
    p = game.players[pid]
    others = [c for c in p.hand if c["uid"] != ci["uid"]]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def pick(c):
        if take(p.hand, c):
            p.discard.append(c)

    def done():
        need = 5 - len(p.hand)
        d = game._draw_cards(pid, need) if need > 0 else 0
        log(game, f"🎩 [루디] {d}장 드로우")

    if p.is_ai:
        done()
    else:
        pick_cards(game, pid, "🎩 루디: 드로우 전에 트래쉬할 카드", lambda: list(p.hand), len(others), pick, on_done=done)
    return True, "루디"


@handler("Philippe")
def _philippe(game, pid, ci, cd):
    p = game.players[pid]
    pool = [s for s in own_slots(game, pid) if H.is_type(game, s, "Metal")]
    if not pool or not any(c["card_id"] == "energy-metal" for c in p.discard):
        return False, "강철 포켓몬 또는 트래쉬의 기본 강철 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl:
            es = [c for c in p.discard if c["card_id"] == "energy-metal"][:2]
            for e in es:
                take(p.discard, e)
                sl.attached_energies.append(e)
            log(game, f"⚙️ [지프] [{sl.card_def['name']}]에게 기본 강철 에너지 {len(es)}장 부착")

    ask_slot(game, pid, pid, "⚙️ 지프: 에너지를 붙일 강철 포켓몬", pool, cb)
    return True, "지프"


@handler("Picnicker")
def _picnicker(game, pid, ci, cd):
    if not game.players[pid].deck:
        return False, "덱에 카드가 없습니다."
    game._consume_trainer_card(pid, ci, cd)
    n = 4 if game._flip_coin() else 2
    d = game._draw_cards(pid, n)
    log(game, f"🧺 [피크닉걸] {d}장 드로우")
    return True, f"{d}장 드로우"


@handler("Rosa's Encouragement")
def _rosa(game, pid, ci, cd):
    p = game.players[pid]
    if game.remaining_prizes_count(pid) <= game.remaining_prizes_count(1 - pid):
        return False, "내 남은 프라이즈가 상대보다 많을 때만 사용할 수 있습니다."
    pool = [s for s in own_slots(game, pid) if s.card_def.get("stage") == "stage2"]
    if not pool:
        return False, "2진화 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl:
            es = [c for c in p.discard if is_basic_e(CARDS[c["card_id"]])][:2]
            for e in es:
                take(p.discard, e)
                sl.attached_energies.append(e)
            log(game, f"🌹 [명희의 격려] [{sl.card_def['name']}]에게 기본 에너지 {len(es)}장 부착")

    ask_slot(game, pid, pid, "🌹 명희의 격려: 에너지를 붙일 2진화 포켓몬", pool, cb)
    return True, "명희의 격려"


@handler("Roxie's Performance")
def _roxie(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    H.add_player_effect(game, 1 - pid, "poison_cant_retreat", game.turn_number + 1, game.turn_number + 1)
    log(game, "🎸 [보미카의 라이브] 다음 상대 차례에 독 상태 포켓몬은 후퇴할 수 없습니다!")
    return True, "보미카의 라이브"


@handler("Ruffian")
def _ruffian(game, pid, ci, cd):
    opp = game.players[1 - pid]
    pool = [s for s in H.all_slots(opp) if (s.attached_tool or H.special_energy_names(s)) and not H.trainer_effects_blocked(game, pid, s, "supporter")]
    if not pool:
        return False, "도구나 특수 에너지가 붙은 상대 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if not sl:
            return
        if sl.attached_tool:
            opp.discard.append(sl.attached_tool)
            sl.attached_tool = None
        sp = next((e for e in sl.attached_energies if CARDS[e["card_id"]].get("subtype") == "special"), None)
        if sp:
            sl.attached_energies.remove(sp)
            opp.discard.append(sp)
        log(game, f"😠 [무서운 청년] 상대 [{sl.card_def['name']}]의 도구/특수 에너지를 트래쉬!")

    ask_slot(game, pid, 1 - pid, "😠 무서운 청년: 대상 상대 포켓몬", pool, cb,
             ai_pick=lambda ss: max(ss, key=lambda s: (s.attached_tool is not None) + len(H.special_energy_names(s))))
    return True, "무서운 청년"


@handler("Rust Syndicate Grunt")
def _rust_grunt(game, pid, ci, cd):
    opp = game.players[1 - pid]
    if game.ko_suffered_on_turn.get(pid) != game.turn_number - 1:
        return False, "직전 상대 차례에 내 포켓몬이 기절했을 때만 사용할 수 있습니다."
    pool = [s for s in H.all_slots(opp) if s.attached_energies and not H.trainer_effects_blocked(game, pid, s, "supporter")]
    if not pool:
        return False, "에너지가 붙은 상대 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def cb(sl):
        if sl and sl.attached_energies:
            opp.discard.append(sl.attached_energies.pop(0))
            log(game, f"🔧 [녹슨단 조무래기] 상대 [{sl.card_def['name']}]의 에너지 트래쉬!")

    ask_slot(game, pid, 1 - pid, "🔧 에너지를 트래쉬할 상대 포켓몬", pool, cb,
             ai_pick=lambda ss: max(ss, key=lambda s: len(s.attached_energies)))
    return True, "녹슨단 조무래기"


@handler("Salvatore")
def _salvatore(game, pid, ci, cd):
    p = game.players[pid]
    names = {s.card_def["en_name"] for s in own_slots(game, pid)}
    pool = [c for c in p.deck if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("evolves_from") in names
            and not CARDS[c["card_id"]].get("abilities")]
    game._consume_trainer_card(pid, ci, cd)
    if not pool:
        game.rng.shuffle(p.deck)
        return True, "대상 없음"

    def pick(c):
        targets = [s for s in own_slots(game, pid) if s.card_def["en_name"] == CARDS[c["card_id"]].get("evolves_from")]

        def to(sl):
            if sl and take(p.deck, c):
                sl.evolve(c, game.turn_number)
                log(game, f"🧓 [세이지] [{sl.card_def['name']}](으)로 진화!", "evolve")
                from engine.effect_interpreter import trigger_on_evolve_ability
                trigger_on_evolve_ability(game, pid, sl)
            game.rng.shuffle(p.deck)

        ask_slot(game, pid, pid, "🧓 진화시킬 포켓몬", targets, to)

    pick_cards(game, pid, "🧓 세이지: 덱에서 진화 카드 선택", lambda: pool, 1, pick,
               ai_rank=lambda c: CARDS[c["card_id"]].get("hp") or 0, on_done=None)
    return True, "세이지"


@handler("Surfer")
def _surfer(game, pid, ci, cd):
    p = game.players[pid]
    if not p.bench:
        return False, "벤치에 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def after(old, new):
        need = 5 - len(p.hand)
        if need > 0:
            game._draw_cards(pid, need)

    _switch_own(game, pid, "🏄 서퍼: 교체할 벤치 포켓몬", after)
    return True, "서퍼"


@handler("Zinnia's Trust")
def _zinnia(game, pid, ci, cd):
    p = game.players[pid]
    if not p.bench:
        return False, "벤치에 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def after(old, new):
        if old and old.attached_energies:
            new.attached_energies.append(old.attached_energies.pop(0))

    _switch_own(game, pid, "🐉 피아나의 신뢰: 교체할 벤치 포켓몬", after)
    return True, "피아나의 신뢰"


@handler("Team Rocket's Giovanni")
def _giovanni(game, pid, ci, cd):
    p, opp = game.players[pid], game.players[1 - pid]
    tr = lambda s: s.card_def.get("owner") == "Team Rocket"
    if not p.active or not tr(p.active) or not any(tr(b) for b in p.bench):
        return False, "배틀/벤치에 로켓단의 포켓몬이 있어야 합니다."
    game._consume_trainer_card(pid, ci, cd)

    def after(old, new):
        pool = [b for b in opp.bench if not H.trainer_effects_blocked(game, pid, b, "supporter")]
        if not pool:
            return

        def cb(sl):
            if sl and sl in opp.bench:
                game.switch_active_with_bench(1 - pid, opp.bench.index(sl))
                log(game, f"🕴️ [로켓단의 비주기] 상대 [{sl.card_def['name']}]을(를) 끌어냈습니다!")

        ask_slot(game, pid, 1 - pid, "🕴️ 끌어낼 상대 벤치 포켓몬", pool, cb,
                 ai_pick=lambda ss: min(ss, key=lambda s: s.current_hp(game, 1 - pid)))

    _switch_own(game, pid, "🕴️ 로켓단의 비주기: 교체할 벤치의 로켓단 포켓몬", after, pred=tr)
    return True, "로켓단의 비주기"


@handler("Tarragon")
def _tarragon(game, pid, ci, cd):
    p = game.players[pid]
    pool_fn = lambda: [c for c in p.discard if (CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("type") == "Fighting")
                       or c["card_id"] == "energy-fighting"]
    if not pool_fn():
        return False, "트래쉬에 격투 포켓몬/기본 격투 에너지가 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def pick(c):
        if take(p.discard, c):
            p.hand.append(c)

    pick_cards(game, pid, "🥋 타라곤: 패로 가져올 카드", pool_fn, 4, pick)
    return True, "타라곤"


@handler("Tate & Liza's Training")
def _tate_liza(game, pid, ci, cd):
    p = game.players[pid]
    if not p.deck:
        return False, "덱에 카드가 없습니다."
    to_hand = "Legendary" in (game.active_stadium_en_name() or "")
    game._consume_trainer_card(pid, ci, cd, to_discard=not to_hand)
    d = game._draw_cards(pid, 2)
    if to_hand and d:
        p.hand.append(ci)
    elif to_hand:
        p.discard.append(ci)
    log(game, f"🔮 [풍&란의 수련] {d}장 드로우")
    return True, f"{d}장 드로우"


@handler("Team Rocket's Archer")
def _archer(game, pid, ci, cd):
    if game.ko_suffered_on_turn.get(pid) != game.turn_number - 1 or not any(
            CARDS[c].get("owner") == "Team Rocket" for c in game.ko_cards_last_turn.get(pid, [])):
        return False, "직전 상대 차례에 로켓단의 포켓몬이 기절했을 때만 사용할 수 있습니다."
    game._consume_trainer_card(pid, ci, cd)
    for i in (0, 1):
        pl = game.players[i]
        pl.deck.extend(pl.hand)
        pl.hand = []
        game.rng.shuffle(pl.deck)
    game._draw_cards(pid, 5)
    game._draw_cards(1 - pid, 3)
    log(game, "🚀 [로켓단의 아폴로] 나 5장 / 상대 3장 드로우")
    return True, "로켓단의 아폴로"


@handler("Team Rocket's Ariana")
def _ariana(game, pid, ci, cd):
    p = game.players[pid]
    game._consume_trainer_card(pid, ci, cd)
    target = 8 if all(s.card_def.get("owner") == "Team Rocket" for s in own_slots(game, pid)) else 5
    need = target - len(p.hand)
    d = game._draw_cards(pid, need) if need > 0 else 0
    log(game, f"🚀 [로켓단의 아테나] {d}장 드로우")
    return True, f"{d}장 드로우"


@handler("Team Rocket's Petrel")
def _petrel(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c["category"] == "trainer", 1, "🚀 로켓단의 람다: 패로 가져올 트레이너스")
    return True, "로켓단의 람다"


@handler("Team Rocket's Proton")
def _proton(game, pid, ci, cd):
    game._consume_trainer_card(pid, ci, cd)
    game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c.get("stage") == "basic" and c.get("owner") == "Team Rocket", 3,
                           "🚀 로켓단의 랜스: 로켓단의 기본 포켓몬")
    return True, "로켓단의 랜스"


@handler("Tyme")
def _tyme(game, pid, ci, cd):
    p = game.players[pid]
    pool = [c for c in p.hand if CARDS[c["card_id"]]["category"] == "pokemon"]
    if not pool:
        return False, "패에 포켓몬이 없습니다."
    game._consume_trainer_card(pid, ci, cd)

    def chosen(c):
        hp = CARDS[c["card_id"]].get("hp") or 0

        def guessed(v):
            try:
                right = int(v) == hp
            except (TypeError, ValueError):
                right = False
            winner = 1 - pid if right else pid
            game._draw_cards(winner, 4)
            log(game, f"⏱️ [타임] 상대의 추측 HP {v} → {'정답! 상대' if right else '오답! 내가'} 4장 드로우 (실제 HP {hp})")

        hps = sorted({h for h in range(30, 360, 10)})
        guess_ai = game.rng.choice([60, 70, 90, 110, 120, 130, 220, 230, 260, 280])
        ask(game, 1 - pid, f"⏱️ 타임: 상대가 고른 포켓몬 [{CARDS[c['card_id']]['name']}]의 HP를 맞히세요",
            [{"value": str(h), "label": f"HP {h}"} for h in hps], guessed, str(guess_ai))

    pick_cards(game, pid, "⏱️ 타임: 상대에게 맞히게 할 패의 포켓몬", lambda: pool, 1, chosen,
               ai_rank=lambda c: CARDS[c["card_id"]].get("hp") or 0)
    return True, "타임"


@handler("Xerosic's Machinations")
def _xerosic(game, pid, ci, cd):
    if len(game.players[1 - pid].hand) <= 3:
        return False, "상대 패가 3장 이하입니다."
    game._consume_trainer_card(pid, ci, cd)
    queue_discard_to(game, 1 - pid, 3, "🦹 크세로시키의 음모: 패가 3장이 되도록 {n}장을 트래쉬하세요")
    return True, "크세로시키의 음모"


# =============================================================================
# Active Stadium effects
# =============================================================================
def use_stadium(game, pid: int, en_name: str) -> Optional[Result]:
    p = game.players[pid]
    st = game.stadium

    def mark():
        st["used_turn"][pid] = game.turn_number

    if en_name == "Academy at Night":
        if not p.hand:
            return False, "패에 카드가 없습니다."
        mark()

        def pick(c):
            if take(p.hand, c):
                p.deck.insert(0, c)
                log(game, "🌙 [밤의 아카데미] 패의 카드 1장을 덱 위에 놓았습니다.")

        pick_cards(game, pid, "🌙 밤의 아카데미: 덱 위에 놓을 패의 카드", lambda: list(p.hand), 1, pick)
        return True, "밤의 아카데미"
    if en_name == "Community Center":
        if not any(CARDS[c].get("subtype") == "supporter" for c in game.played_this_turn.get(pid, [])):
            return False, "이번 차례에 서포터를 사용해야 합니다."
        mark()
        for s in own_slots(game, pid):
            H.heal_slot(game, pid, s, 10)
        log(game, "🏛️ [공민관] 내 포켓몬 전원 HP 10 회복!")
        return True, "공민관"
    if en_name == "Fossil Quarry":
        if len(p.bench) >= game.max_bench_size(pid):
            return False, "벤치가 가득 찼습니다."
        mark()
        n = min(2, game.max_bench_size(pid) - len(p.bench))
        fossils = [c for c in p.deck if CARDS[c["card_id"]].get("subtype") == "item" and "Antique" in CARDS[c["card_id"]]["en_name"]][:n]
        for c in fossils:
            take(p.deck, c)
            p.bench.append(game.create_fossil_slot(c))
        game.rng.shuffle(p.deck)
        log(game, f"⛏️ [화석 채굴장] 화석 {len(fossils)}장을 벤치에 놓았습니다.")
        return True, "화석 채굴장"
    if en_name == "Lumiose City":
        if len(p.bench) >= game.max_bench_size(pid):
            return False, "벤치가 가득 찼습니다."
        mark()
        game.queue_bench_search(pid, lambda c: True, 1, "🗼 미르시티: 벤치로 내보낼 기본 포켓몬")
        log(game, "🗼 [미르시티] 덱에서 기본 포켓몬을 벤치로! 이 차례가 끝납니다.")
        end_turn_after(game, pid)
        return True, "미르시티"
    if en_name == "Prism Tower":
        if len(p.hand) < 2:
            return False, "패에서 트래쉬할 카드 2장이 필요합니다."
        mark()
        state = {"n": 0}

        def pick(c):
            if take(p.hand, c):
                p.discard.append(c)
                state["n"] += 1

        def done():
            if state["n"] >= 2:
                game._draw_cards(pid, 1)
                log(game, "🌈 [프리즘타워] 2장 트래쉬 후 1장 드로우")

        pick_cards(game, pid, "🌈 프리즘타워: 트래쉬할 카드", lambda: list(p.hand), 2, pick,
                   ai_rank=lambda c: CARDS[c["card_id"]]["category"] == "energy", on_done=done)
        return True, "프리즘타워"
    if en_name == "Spikemuth Gym":
        mark()
        game.queue_deck_search(pid, lambda c: c["category"] == "pokemon" and c.get("owner") == "Marnie", 1, "🎸 스파이크마을 체육관: 마리의 포켓몬")
        return True, "스파이크마을 체육관"
    if en_name == "Team Rocket's Factory":
        if not any(CARDS[c].get("subtype") == "supporter" and "Team Rocket" in CARDS[c]["en_name"] for c in game.played_this_turn.get(pid, [])):
            return False, "이번 차례에 '로켓단' 서포터를 사용해야 합니다."
        mark()
        d = game._draw_cards(pid, 2)
        log(game, f"🏭 [로켓단의 팩토리] {d}장 드로우")
        return True, "로켓단의 팩토리"
    return None


def stadium_play_blocked(game, pid: int, cdef: dict) -> Optional[str]:
    if cdef.get("en_name") == "Ange Floette":
        if game.active_stadium_en_name() != "Prism Tower":
            return "필드의 [프리즘타워]를 트래쉬해야 낼 수 있습니다."
    return None
