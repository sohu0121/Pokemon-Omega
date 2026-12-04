"""
Compositional attack-text engine for every H / I / J Pokémon attack.

The English rules text of an attack is split into sentences, and each sentence is matched
against a library of clause handlers:
    * conditions  - "If <condition>, <effect>"            -> eval_cond()
    * counters    - "... for each <thing>"                -> count_of()
    * targets     - "... to 1 of your opponent's Benched" -> targets / choices
    * effects     - damage, conditions, healing, energy, deck/hand/discard, lingering effects ...

The same code runs in three modes:
    * dry  : pure estimation for the AI (no side effects, optimistic coin flips)
    * plan : dry run that records which player choices are still missing (human players)
    * real : executes the attack
"""

import re
from typing import Callable, Dict, List, Optional, Tuple

from engine.cards import CARDS
from engine import effect_hooks as H

TYPE_WORDS = ("grass", "fire", "water", "lightning", "psychic", "fighting", "darkness", "metal", "dragon", "colorless")
T_RE = r"(grass|fire|water|lightning|psychic|fighting|darkness|metal|dragon|colorless)"
STATUS_WORDS = ("poisoned", "burned", "asleep", "paralyzed", "confused")
STATUS_KO = {"poisoned": "독", "burned": "화상", "asleep": "잠듦", "paralyzed": "마비", "confused": "혼란"}

REMINDER_RE = re.compile(
    r"\((?:don't apply weakness and resistance for benched pokémon|your opponent chooses the new active pokémon|"
    r"this includes new pokémon that come into play|you can choose the same pokémon more than once|"
    r"pokémon ex, pokémon v[^)]*|have rule boxes|that prize card remains face up for the rest of the game|"
    r"the amount of weakness doesn't change|discard all cards attached to this pokémon)\.?\)",
    re.I,
)

NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def _n(s: str) -> int:
    s = (s or "").strip().lower()
    if s.isdigit():
        return int(s)
    return NUM_WORDS.get(s, 1)


class NeedChoice(Exception):
    pass


class AtkCtx:
    def __init__(self, game, pid, attacker, defender, atk, choices=None, mode="real", depth=0):
        self.game = game
        self.pid = pid
        self.p = game.players[pid]
        self.opp = game.players[1 - pid]
        self.attacker = attacker
        self.defender = defender
        self.atk = atk
        self.mode = mode
        self.depth = depth
        self.dry = mode in ("dry", "plan")
        self.choices = choices if choices is not None else {}
        self.missing: List[dict] = []
        self.dmg = int(atk.get("damage") or 0)
        self.notes: List[str] = []
        self.ignore_weak = False
        self.ignore_res = False
        self.ignore_def_effects = False
        self.weak_mult = None
        self.heads = 0
        self.tails = 0
        self.last_flip: Optional[bool] = None
        self.did: Optional[bool] = None
        self.discarded = 0
        self.nothing = False
        self.stop = False
        self.post: List[Callable[[int], None]] = []
        self.extra_prizes = 0
        self.unhandled: List[str] = []
        self.sent_idx = 0
        self.sub_idx = 0
        self.found_cards: List[dict] = []
        self.chosen_targets: List = []
        self._flip_toggle = True
        self.bench_dealt = 0

    # ------------------------------------------------------------------ utils
    @property
    def ai(self) -> bool:
        return self.p.is_ai

    def note(self, s: str) -> None:
        if not self.dry:
            self.notes.append(s)

    def flip(self) -> bool:
        if self.dry:
            self._flip_toggle = not self._flip_toggle
            return not self._flip_toggle
        res = self.game._flip_coin()
        return res

    def flips(self, n: int) -> int:
        n = max(0, int(n))
        heads = sum(1 for _ in range(n) if self.flip())
        # Backtrack Badge: Colorless Pokémon may re-flip once per turn
        if (not self.dry and n > 0 and heads * 2 < n and H.tool_name(self.game, self.attacker) == "Backtrack Badge"
                and H.is_type(self.game, self.attacker, "Colorless") and self.game.backtrack_used_turn != self.game.turn_number):
            self.game.backtrack_used_turn = self.game.turn_number
            heads = sum(1 for _ in range(n) if self.flip())
            self.note("리트라이 배지로 다시 던짐")
        return heads

    def key(self) -> str:
        self.sub_idx += 1
        return f"s{self.sent_idx}:{self.sub_idx}"

    def choose(self, kind: str, title: str, options: list, auto, ai_pick=None):
        """kind: opp_target / own_target / option. options: list of dict(value,label,...)."""
        k = self.key()
        if k in self.choices:
            return self.choices[k]
        if not options:
            return None
        if self.mode == "plan" and not self.ai:
            self.missing.append({"key": k, "kind": kind, "title": title, "options": options})
            return auto() if callable(auto) else auto
        if callable(ai_pick):
            return ai_pick()
        return auto() if callable(auto) else auto

    # ------------------------------------------------------------- targets
    def opp_slots(self, bench_only=False, pred=None) -> list:
        pool = list(self.opp.bench) if bench_only else H.all_slots(self.opp)
        return [s for s in pool if pred is None or pred(s)]

    def own_slots(self, bench_only=False, pred=None) -> list:
        pool = list(self.p.bench) if bench_only else H.all_slots(self.p)
        return [s for s in pool if pred is None or pred(s)]

    def pick_opp(self, title: str, pool: list, value_fn=None):
        if not pool:
            return None
        if len(pool) == 1:
            self.key()
            return pool[0]

        def auto():
            def sc(s):
                hp = s.current_hp(self.game, 1 - self.pid)
                return (0 if (value_fn and value_fn(s) >= hp) else 1, -int(s.card_def.get("prize_value", 1)), hp)
            return min(pool, key=sc)

        opts = [{"value": H.slot_key(self.opp, s), "slot": s} for s in pool]
        v = self.choose("opp_target", title, opts, lambda: H.slot_key(self.opp, auto()))
        if isinstance(v, str):
            for s in pool:
                if H.slot_key(self.opp, s) == v:
                    return s
        return auto()

    def pick_own(self, title: str, pool: list, prefer="damaged"):
        if not pool:
            return None
        if len(pool) == 1:
            self.key()
            return pool[0]

        def auto():
            if prefer == "damaged":
                return max(pool, key=lambda s: s.damage)
            if prefer == "energy":
                return max(pool, key=lambda s: (s.card_def.get("is_ex", False), -len(s.attached_energies)))
            if prefer == "weak":
                return min(pool, key=lambda s: (len(s.attached_energies), s.card_def.get("hp", 0)))
            return pool[0]

        opts = [{"value": H.slot_key(self.p, s), "slot": s} for s in pool]
        v = self.choose("own_target", title, opts, lambda: H.slot_key(self.p, auto()))
        if isinstance(v, str):
            for s in pool:
                if H.slot_key(self.p, s) == v:
                    return s
        return auto()

    def yes_no(self, title: str, ai_default=True) -> bool:
        opts = [{"value": "yes", "label": "예 (사용한다)"}, {"value": "no", "label": "아니오"}]
        v = self.choose("option", title, opts, "yes" if ai_default else "no")
        return v == "yes"

    def pick_count(self, title: str, max_n: int, ai_n: int) -> int:
        if max_n <= 0:
            self.key()
            return 0
        opts = [{"value": str(i), "label": f"{i}장"} for i in range(max_n + 1)]
        v = self.choose("option", title, opts, str(max(0, min(max_n, ai_n))))
        try:
            return max(0, min(max_n, int(v)))
        except (TypeError, ValueError):
            return 0

    # --------------------------------------------------------- side effects
    def opp_blocked(self, target) -> bool:
        return H.attack_effects_blocked(self.game, self.pid, target)

    def set_status(self, target, status: str, owner: int) -> bool:
        if self.dry or target is None:
            return False
        if owner != self.pid and self.opp_blocked(target):
            return False
        if status == "asleep" and H.has_ability(self.game, target, "Insomnia"):
            return False
        if "Bubbly Water Energy" in H.energy_names(target) and H.is_type(self.game, target, "Water"):
            return False
        ok = target.try_apply_status(self.game, owner, status)
        if ok:
            self.note(f"{STATUS_KO[status]} 부여")
        return ok

    def damage_other(self, target, amount: int, wr=False):
        if self.dry or target is None or amount <= 0:
            return 0
        owner = H.owner_pid(self.game, target)
        if owner == 1 - self.pid and self.opp.active is target and target is self.defender:
            # Damage to the opponent's Active goes through the main pipeline
            self.dmg_active_extra(amount)
            return amount
        dealt = H.damage_by_attack(self.game, self.pid, self.attacker, target, amount, self.notes, apply_wr=wr,
                                   ignore_effects=self.ignore_def_effects)
        self.bench_dealt += dealt
        return dealt

    def dmg_active_extra(self, amount: int):
        self.dmg += amount

    def counters(self, target, amount: int):
        if self.dry or target is None:
            return 0
        return H.place_counters(self.game, self.pid, target, amount, "attack")

    def discard_from_slot(self, sl, energies: list, owner: int):
        if self.dry:
            return
        uids = {e["uid"] for e in energies}
        sl.attached_energies = [e for e in sl.attached_energies if e["uid"] not in uids]
        self.game.players[owner].discard.extend(energies)

    def ko(self, target):
        if self.dry or target is None:
            return
        target.damage = max(target.damage, target.effective_max_hp(self.game, H.owner_pid(self.game, target)) + 9999)


# =============================================================================
# Text helpers
# =============================================================================
def split_sentences(text: str) -> List[str]:
    t = (text or "").replace("’", "'").replace("\n", " ")
    t = REMINDER_RE.sub("", t)
    t = re.sub(r"\(apply weakness as [x×](\d+)\.?\)", r"Apply weakness as x\1.", t, flags=re.I)
    parts = re.split(r"(?<=[.!])\s+(?=[A-Z(•])|(?<=\))\s+(?=[A-Z])", t)
    out = []
    for s in parts:
        s = s.strip().strip("()").strip()
        if s:
            out.append(s.lower().rstrip(".").strip())
    return out


def type_cap(t: Optional[str]) -> Optional[str]:
    return t.capitalize() if t else None


def filter_from_phrase(phrase: str, ctx: Optional[AtkCtx] = None) -> Callable[[dict], bool]:
    """Turns 'basic fire energy cards', 'basic pokémon', 'lightning pokémon', 'supporter card' ... into a predicate."""
    ph = phrase.strip().lower()
    ph = re.sub(r"\b(cards?|and put (it|them).*)$", "", ph).strip()
    m = re.match(r"(?:in any combination of )?(.+?) and (.+)$", ph)
    if m and ("pokémon" in m.group(1) or "energy" in m.group(1)) and not ph.startswith("basic energy cards of"):
        f1, f2 = filter_from_phrase(m.group(1), ctx), filter_from_phrase(m.group(2), ctx)
        return lambda cd: f1(cd) or f2(cd)
    m = re.match(r"(basic )?" + T_RE + r" energy", ph)
    if m:
        et = type_cap(m.group(2))
        return lambda cd: cd["category"] == "energy" and cd.get("subtype") == "basic" and cd.get("energy_type") == et
    if re.match(r"basic energy", ph):
        return lambda cd: H.is_basic_energy(cd)
    if re.match(r"(special )?energy", ph):
        return lambda cd: cd["category"] == "energy"
    if "supporter" in ph:
        if "team rocket" in ph:
            return lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter" and "Team Rocket" in cd["en_name"]
        return lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter"
    if "pokémon tool" in ph:
        return lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "tool"
    if re.match(r"items?\b", ph) or "item card" in ph:
        return lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "item"
    if "stadium" in ph:
        return lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "stadium"
    if "trainer" in ph:
        return lambda cd: cd["category"] == "trainer"
    m = re.search(r"pokémon with " + T_RE + r" resistance", ph)
    if m:
        rt = type_cap(m.group(1))
        return lambda cd: cd["category"] == "pokemon" and cd.get("resistance") == rt
    m = re.search(r'pokémon that (?:have|has) "(.+?)" in (?:their|its) name', ph)
    if m:
        nm = m.group(1)
        return lambda cd: cd["category"] == "pokemon" and nm.lower() in cd["en_name"].lower()
    m = re.search(r"pokémon that are the same type as any basic energy attached to this pokémon", ph)
    if m and ctx is not None:
        types = {CARDS[e["card_id"]].get("energy_type") for e in ctx.attacker.attached_energies if H.is_basic_energy(CARDS[e["card_id"]])}
        return lambda cd: cd["category"] == "pokemon" and cd.get("type") in types
    owner = None
    m = re.search(r"(steven|misty|lillie|ethan|erika|team rocket|hop|n|cynthia|marnie|arven|iono|larry)'s pokémon", ph)
    if m:
        owner = {"team rocket": "Team Rocket", "n": "N"}.get(m.group(1), m.group(1).capitalize())
    basic = bool(re.search(r"\bbasic\b", ph))
    evo = "evolution" in ph
    stage = None
    m = re.search(r"stage (\d)", ph)
    if m:
        stage = f"stage{m.group(1)}"
    m = re.search(T_RE + r" pokémon", ph)
    ptype = type_cap(m.group(1)) if m else None
    is_ex = "pokémon ex" in ph
    tera = "tera" in ph
    if "pokémon" in ph or owner:
        def f(cd, owner=owner, basic=basic, evo=evo, stage=stage, ptype=ptype, is_ex=is_ex, tera=tera):
            if cd["category"] != "pokemon":
                return False
            if owner and cd.get("owner") != owner:
                return False
            if basic and cd.get("stage") != "basic":
                return False
            if evo and cd.get("stage") == "basic":
                return False
            if stage and cd.get("stage") != stage:
                return False
            if ptype and cd.get("type") != ptype:
                return False
            if is_ex and not cd.get("is_ex"):
                return False
            if tera and not cd.get("is_tera"):
                return False
            return True
        return f
    # Specific card names: "lampent", "fennel cards", "transformation tome cards", "maushold and maushold ex"
    names = [n.strip() for n in re.split(r",| or | and ", ph) if n.strip()]
    names = [re.sub(r"^(?:in any combination of |up to \d+ )", "", n) for n in names]
    return lambda cd: any(cd["en_name"].lower() == n or cd["en_name"].lower() == n.rstrip("s") for n in names)


# =============================================================================
# Conditions
# =============================================================================
def _status_list(s: str) -> List[str]:
    return [w for w in STATUS_WORDS if w in s]


def eval_cond(ctx: AtkCtx, c: str) -> Optional[bool]:
    g, p, opp, a, d = ctx.game, ctx.p, ctx.opp, ctx.attacker, ctx.defender
    c = c.strip().lower()
    dcd = d.card_def if d else {}
    acd = a.card_def

    if c in ("heads",):
        return bool(ctx.last_flip)
    if c in ("tails",):
        return ctx.last_flip is False
    if c in ("you do", "you did", "you discarded any cards in this way", "you attached energy to a pokémon in this way"):
        return bool(ctx.did)
    if c in ("you can't", "you can't discard any") or re.fullmatch(r"you can't discard (\d+) cards?(?: in this way)?", c):
        return not ctx.did
    if c == "you use this attack when you have exactly 1 prize card remaining":
        return g.remaining_prizes_count(ctx.pid) == 1
    if c == "1 of your other ancient pokémon used an attack during your last turn":
        return any(s is not a and s.card_def.get("is_ancient") and s.last_attack_turn == g.turn_number - 2 for s in H.all_slots(p))
    if c == "you discarded a pokémon tool in this way":
        return bool(ctx.did)
    if c == "you put any pokémon onto your bench in this way":
        return bool(ctx.did)
    m = re.fullmatch(r"(both|all) of them are heads", c)
    if m:
        return ctx.tails == 0 and ctx.heads > 0
    if c in ("either of them is heads", "any of them are heads"):
        return ctx.heads > 0
    if c in ("both of them are tails",):
        return ctx.heads == 0
    if c in ("either of them is tails",):
        return ctx.tails > 0
    m = re.fullmatch(r"at least (\d+) of them are heads", c)
    if m:
        return ctx.heads >= int(m.group(1))
    m = re.fullmatch(r"(\d+) of them (?:is|are) heads", c)
    if m:
        return ctx.heads == int(m.group(1))

    # --- Opponent's Active Pokémon
    if d is not None:
        m = re.fullmatch(r"your opponent's active pokémon is (?:a|an) (.+)", c)
        if m:
            what = m.group(1)
            if what.startswith("pokémon ex"):
                return bool(dcd.get("is_ex"))
            if what in ("evolution pokémon", "evolved pokémon"):
                return H.is_evolution(dcd)
            if what == "basic pokémon":
                return dcd.get("stage") == "basic"
            if what == "tera pokémon":
                return bool(dcd.get("is_tera"))
            mm = re.fullmatch(r"stage (\d) pokémon", what)
            if mm:
                return dcd.get("stage") == f"stage{mm.group(1)}"
            mm = re.fullmatch(T_RE + r" pokémon", what)
            if mm:
                return H.is_type(g, d, type_cap(mm.group(1)))
        if c == "your opponent's active pokémon isn't a pokémon ex":
            return not dcd.get("is_ex")
        if c == "the defending pokémon is a basic pokémon":
            return dcd.get("stage") == "basic"
        if c in ("your opponent's active pokémon already has any damage counters on it",):
            return d.damage > 0
        if c == "your opponent's active pokémon has no damage counters on it before this attack does damage":
            return d.damage == 0
        m = re.fullmatch(r"your opponent's active pokémon has exactly (\d+) damage counters on it", c)
        if m:
            return d.damage == 10 * int(m.group(1))
        m = re.fullmatch(r"your opponent's active pokémon is ([a-z, ]+)", c)
        if m and _status_list(m.group(1)):
            return any(s in d.statuses for s in _status_list(m.group(1)))
        m = re.fullmatch(r"your opponent's active pokémon isn't (\w+)", c)
        if m and m.group(1) in STATUS_WORDS:
            return m.group(1) not in d.statuses
        if c == "your opponent's active pokémon is affected by a special condition":
            return bool(d.statuses)
        if c == "your opponent's active pokémon has a pokémon tool attached":
            return d.attached_tool is not None
        if c == "your opponent's active pokémon has any special energy attached":
            return bool(H.special_energy_names(d))
        m = re.fullmatch(r"your opponent's active pokémon has " + T_RE + " resistance", c)
        if m:
            return dcd.get("resistance") == type_cap(m.group(1))
        if c == "your opponent's active pokémon has no retreat cost":
            return d.effective_retreat_cost(g, 1 - ctx.pid) == 0
        m = re.fullmatch(r"the retreat cost of your opponent's active pokémon is (\w+?)(\w+) or more", c)
        if m:
            return d.effective_retreat_cost(g, 1 - ctx.pid) >= 2
        if c == "this pokémon and your opponent's active pokémon have the same amount of energy attached":
            return H.count_energy(g, a) == H.count_energy(g, d)
        if c == "this pokémon has more energy attached than your opponent's active pokémon":
            return H.count_energy(g, a) > H.count_energy(g, d)
        if c == "your opponent's pokémon is knocked out by damage from this attack":
            return None

    # --- This Pokémon
    if c == "this pokémon has any damage counters on it":
        return a.damage > 0
    if c == "this pokémon has no damage counters on it":
        return a.damage == 0
    m = re.fullmatch(r"this pokémon has (\d+) or more damage counters on it", c)
    if m:
        return a.damage >= 10 * int(m.group(1))
    if c == "this pokémon has a pokémon tool attached":
        return a.attached_tool is not None
    if c == "this pokémon has any special energy attached":
        return bool(H.special_energy_names(a))
    m = re.fullmatch(r"this pokémon has any " + T_RE + r" energy attache[sd]", c)
    if m:
        return H.has_energy_type(g, a, type_cap(m.group(1)))
    m = re.fullmatch(r"this pokémon has (\d+) or more " + T_RE + r" energy attached", c)
    if m:
        return H.count_energy(g, a, type_cap(m.group(2))) >= int(m.group(1))
    m = re.fullmatch(r"this pokémon has at least (\d+) extra energy attached \(in addition to this attack's cost\)", c)
    if m:
        return H.count_energy(g, a) - len(ctx.atk.get("cost") or []) >= int(m.group(1))
    if c == "this pokémon has any team rocket's energy attached":
        return "Team Rocket's Energy" in H.energy_names(a)
    m = re.fullmatch(r"this pokémon has no voltaic " + T_RE + r" energy attached", c)
    if m:
        return "Voltaic Lightning Energy" not in H.energy_names(a)
    if c == "this pokémon was healed during this turn":
        return a.healed_turn == g.turn_number
    if c == "this pokémon moved from your bench to the active spot this turn":
        return a.moved_to_active_turn == g.turn_number
    m = re.fullmatch(r"this pokémon evolved from (.+?) during this turn", c)
    if m:
        return a.entered_turn == g.turn_number and len(a.stack) >= 2 and CARDS[a.stack[-2]["card_id"]]["en_name"].lower() == m.group(1)
    m = re.fullmatch(r"this pokémon used (.+?) during your last turn", c)
    if m:
        return a.last_attack_turn == g.turn_number - 2 and (a.last_attack_name or "").lower() == m.group(1)
    if c == "this pokémon is burned or poisoned":
        return "burned" in a.statuses or "poisoned" in a.statuses
    m = re.fullmatch(r"this pokémon is (\w+)", c)
    if m and m.group(1) in STATUS_WORDS:
        return m.group(1) in a.statuses
    if c == "this pokémon was damaged by an attack during your opponent's last turn":
        return a.damaged_by_attack_turn == g.turn_number - 1

    # --- Stadium
    if c in ("a stadium is in play", "you have a stadium in play"):
        if c == "you have a stadium in play":
            return bool(g.stadium) and g.stadium["owner_pid"] == ctx.pid
        return bool(g.stadium)
    if c == "your opponent has a stadium in play":
        return bool(g.stadium) and g.stadium["owner_pid"] != ctx.pid
    if c == "there is no stadium in play":
        return not g.stadium
    if c == 'a stadium that has "legendary" in its name is in play':
        return bool(g.stadium) and "Legendary" in (g.active_stadium_en_name() or "")

    # --- Prizes
    m = re.fullmatch(r"your opponent has (\d+) or fewer prize cards remaining", c)
    if m:
        return g.remaining_prizes_count(1 - ctx.pid) <= int(m.group(1))
    m = re.fullmatch(r"your opponent has exactly (\d+) prize cards? remaining", c)
    if m:
        return g.remaining_prizes_count(1 - ctx.pid) == int(m.group(1))
    m = re.fullmatch(r"your opponent doesn't have exactly (\d+) or (\d+) prize cards remaining", c)
    if m:
        return g.remaining_prizes_count(1 - ctx.pid) not in (int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r"you have exactly (\d+) prize cards? remaining", c)
    if m:
        return g.remaining_prizes_count(ctx.pid) == int(m.group(1))
    if c == "you have more prize cards remaining than your opponent":
        return g.remaining_prizes_count(ctx.pid) > g.remaining_prizes_count(1 - ctx.pid)

    # --- Knock Outs last turn
    m = re.fullmatch(r"any of your (?:(.+?)'s )?pokémon were knocked out by damage from an attack during your opponent's last turn", c)
    if m:
        if g.ko_suffered_on_turn.get(ctx.pid) != g.turn_number - 1:
            return False
        if m.group(1):
            return any((CARDS[cid].get("owner") or "").lower() == m.group(1) for cid in g.ko_cards_last_turn.get(ctx.pid, []))
        return True

    # --- Energy in play
    m = re.fullmatch(r"you have at least (\d+) " + T_RE + r" energy in play", c)
    if m:
        return sum(H.count_energy(g, s, type_cap(m.group(2))) for s in H.all_slots(p)) >= int(m.group(1))
    m = re.fullmatch(r"you have (\d+) or more energy in play", c)
    if m:
        return sum(H.count_energy(g, s) for s in H.all_slots(p)) >= int(m.group(1))

    # --- Bench state
    if c == "your benched pokémon have any damage counters on them":
        return any(b.damage > 0 for b in p.bench)
    m = re.fullmatch(r"any of your benched (.+?) have any damage counters on them", c)
    if m:
        return any(b.damage > 0 and b.card_def["en_name"].lower() == m.group(1) for b in p.bench)
    m = re.fullmatch(r"all of your benched pokémon have at least (\d+) damage counters? on them", c)
    if m:
        return bool(p.bench) and all(b.damage >= 10 * int(m.group(1)) for b in p.bench)
    if c == "your benched pokémon have any shadowy darkness energy attached":
        return any("Shadowy Darkness Energy" in H.energy_names(b) for b in p.bench)
    m = re.fullmatch(r"you have any (?:stage (\d) )?" + T_RE + r" pokémon on your bench", c)
    if m:
        st = f"stage{m.group(1)}" if m.group(1) else None
        return any(H.is_type(g, b, type_cap(m.group(2))) and (st is None or b.card_def.get("stage") == st) for b in p.bench)
    if c == "you have any tera pokémon on your bench":
        return any(b.card_def.get("is_tera") for b in p.bench)
    m = re.fullmatch(r'a pokémon that has "(.+?)" in its name is on your bench', c)
    if m:
        return any(m.group(1) in b.card_def["en_name"].lower() for b in p.bench)
    m = re.fullmatch(r"(.+?) (?:is|are) on your bench", c)
    if m:
        names = [x.strip() for x in re.split(r" and |,", m.group(1)) if x.strip()]
        bn = {b.card_def["en_name"].lower() for b in p.bench}
        return all(n in bn for n in names)
    m = re.fullmatch(r"you don't have (.+?) on your bench", c)
    if m:
        names = [x.strip() for x in re.split(r" and |,", m.group(1)) if x.strip()]
        bn = {b.card_def["en_name"].lower() for b in p.bench}
        return not all(n in bn for n in names)
    m = re.fullmatch(r"you have (\d+) or fewer benched pokémon", c)
    if m:
        return len(p.bench) <= int(m.group(1))
    m = re.fullmatch(r"your opponent has (\d+) or more benched pokémon", c)
    if m:
        return len(opp.bench) >= int(m.group(1))
    m = re.fullmatch(r"your opponent has any (" + "|".join(TYPE_WORDS) + r"|future) pokémon in play", c)
    if m:
        w = m.group(1)
        if w == "future":
            return any(s.card_def.get("is_future") for s in H.all_slots(opp))
        return any(H.is_type(g, s, type_cap(w)) for s in H.all_slots(opp))
    if c == "any of your pokémon in play are the same type as any of your opponent's pokémon in play":
        mine = {t for s in H.all_slots(p) for t in H.pokemon_types(g, s)}
        theirs = {t for s in H.all_slots(opp) for t in H.pokemon_types(g, s)}
        return bool(mine & theirs)

    # --- Hands & decks & discard
    m = re.fullmatch(r"your opponent has (\d+) or fewer cards in their hand", c)
    if m:
        return len(opp.hand) <= int(m.group(1))
    if c == "you have no cards in your hand":
        return len(p.hand) == 0
    if c == "you have the same number of cards in your hand as your opponent":
        return len(p.hand) == len(opp.hand)
    if c == "you don't have the same number of cards in your hand as your opponent":
        return len(p.hand) != len(opp.hand)
    m = re.fullmatch(r"you don't have exactly (\d+) cards in your hand", c)
    if m:
        return len(p.hand) != int(m.group(1))
    m = re.fullmatch(r"you have exactly (\d+) cards in your hand", c)
    if m:
        return len(p.hand) == int(m.group(1))
    m = re.fullmatch(r"there are (\d+) or fewer cards in your deck", c)
    if m:
        return len(p.deck) <= int(m.group(1))
    m = re.fullmatch(r"you (don't )?have (\d+) or more basic " + T_RE + r" energy cards in your discard pile", c)
    if m:
        n = sum(1 for x in p.discard if x["card_id"] == f"energy-{m.group(3)}")
        res = n >= int(m.group(2))
        return (not res) if m.group(1) else res
    m = re.fullmatch(r"(.+?) is in your discard pile", c)
    if m:
        return any(CARDS[x["card_id"]]["en_name"].lower() == m.group(1) for x in p.discard)
    m = re.fullmatch(r"you have (\d+) or more pokémon that have the hide 'n' sneak ability in your discard pile", c)
    if m:
        n = sum(1 for x in p.discard if any(ab.get("en_name") == "Hide 'n' Sneak" for ab in (CARDS[x["card_id"]].get("abilities") or [])))
        return n >= int(m.group(1))

    # --- Cards played this turn
    m = re.fullmatch(r"you (didn't )?play(?:ed)? (.+?) from your hand during this turn", c)
    if m:
        what = m.group(2)
        played = g.played_this_turn.get(ctx.pid, [])
        if what.startswith("a supporter card that has"):
            res = any(CARDS[cid].get("subtype") == "supporter" and "Team Rocket" in CARDS[cid]["en_name"] for cid in played)
        elif what.startswith("a future supporter"):
            res = any(CARDS[cid].get("subtype") == "supporter" and CARDS[cid].get("is_future") for cid in played)
        elif what.startswith("an ancient supporter"):
            res = any(CARDS[cid].get("subtype") == "supporter" and CARDS[cid].get("is_ancient") for cid in played)
        else:
            res = any(CARDS[cid]["en_name"].lower() == what for cid in played)
        return (not res) if m.group(1) else res
    return None


# =============================================================================
# Counting ("for each ...")
# =============================================================================
def count_of(ctx: AtkCtx, phrase: str) -> Optional[int]:
    g, p, opp, a, d = ctx.game, ctx.p, ctx.opp, ctx.attacker, ctx.defender
    w = phrase.strip().lower()
    w = re.sub(r"\s*\(.*\)$", "", w).strip()
    if w in ("heads",):
        return ctx.heads
    if w in ("tails",):
        return ctx.tails
    if re.fullmatch(r"(?:energy )?cards? (?:you )?discarded in this way|card you discarded in this way|energy card discarded in this way|card you revealed in this way|damage counter you placed in this way", w):
        return ctx.discarded
    if w == "time you chose a pokémon":
        return ctx.discarded
    m = re.fullmatch(r"(trainer|energy|pokémon|future|item|supporter) card you find there", w)
    if m:
        pool = ctx.found_cards or opp.hand
        k = m.group(1)
        def ok(cd):
            if k == "future":
                return bool(cd.get("is_future"))
            if k in ("item", "supporter"):
                return cd.get("subtype") == k
            return cd["category"] == {"pokémon": "pokemon"}.get(k, k)
        return sum(1 for c in pool if isinstance(c, dict) and ok(CARDS[c["card_id"]]))

    m = re.fullmatch(r"(basic |special )?(?:" + T_RE + r" )?energy(?: card)? attached to this pokémon", w)
    if m:
        if m.group(1) == "special ":
            return len(H.special_energy_names(a))
        if m.group(1) == "basic ":
            return H.count_energy_cards(a, H.is_basic_energy)
        return H.count_energy(g, a, type_cap(m.group(2)))
    m = re.fullmatch(r"(?:" + T_RE + r" )?energy attached to your opponent's active pokémon", w)
    if m and d:
        return H.count_energy(g, d, type_cap(m.group(1)))
    if w == "energy attached to both active pokémon":
        return H.count_energy(g, a) + (H.count_energy(g, d) if d else 0)
    m = re.fullmatch(r"(special )?(?:" + T_RE + r" )?energy attached to all of your opponent's pokémon", w)
    if m:
        if m.group(1):
            return sum(len(H.special_energy_names(s)) for s in H.all_slots(opp))
        return sum(H.count_energy(g, s, type_cap(m.group(2))) for s in H.all_slots(opp))
    m = re.fullmatch(T_RE + r" energy and each " + T_RE + r" energy attached to all of your pokémon", w)
    if m:
        return sum(H.count_energy(g, s, type_cap(m.group(1))) + H.count_energy(g, s, type_cap(m.group(2))) for s in H.all_slots(p))
    m = re.fullmatch(r"(?:" + T_RE + r" )?energy attached to all of your (?:(.+?)'s )?pokémon", w)
    if m:
        pool = [s for s in H.all_slots(p) if not m.group(2) or (s.card_def.get("owner") or "").lower() == m.group(2)]
        return sum(H.count_energy(g, s, type_cap(m.group(1))) for s in pool)
    if w == "energy attached to all pokémon":
        return sum(H.count_energy(g, s) for pl in g.players for s in H.all_slots(pl))
    if w == "type of basic energy attached to all of your pokémon":
        return len({CARDS[e["card_id"]].get("energy_type") for s in H.all_slots(p) for e in s.attached_energies if H.is_basic_energy(CARDS[e["card_id"]])})

    if w == "damage counter on this pokémon":
        return a.damage // 10
    if w in ("damage counter on your opponent's active pokémon",) and d:
        return d.damage // 10
    if w == "damage counter on all of your opponent's pokémon":
        return sum(s.damage for s in H.all_slots(opp)) // 10
    m = re.fullmatch(r"damage counter on all of your benched (.+?)(?: pokémon)?", w)
    if m:
        key = m.group(1)
        pool = []
        for b in p.bench:
            cd = b.card_def
            if key in ("", "pokémon"):
                pool.append(b)
            elif key.endswith("'s") and (cd.get("owner") or "").lower() == key[:-2]:
                pool.append(b)
            elif key in TYPE_WORDS and H.is_type(g, b, type_cap(key)):
                pool.append(b)
            elif cd["en_name"].lower() == key:
                pool.append(b)
        return sum(b.damage for b in pool) // 10

    if w == "of your benched pokémon":
        return len(p.bench)
    if w == "of your opponent's benched pokémon":
        return len(opp.bench)
    if w == "benched pokémon":
        return len(p.bench) + len(opp.bench)
    if w == "of your pokémon in play":
        return len(H.all_slots(p))
    if w == "of your pokémon that has any damage counters on it":
        return sum(1 for s in H.all_slots(p) if s.damage > 0)
    if w == "of your benched pokémon that has any damage counters on it":
        return sum(1 for s in p.bench if s.damage > 0)
    m = re.fullmatch(r"of your benched pokémon that has any " + T_RE + " energy attached", w)
    if m:
        return sum(1 for s in p.bench if H.has_energy_type(g, s, type_cap(m.group(1))))
    m = re.fullmatch(r'of your benched pokémon that has "(.+?)" in its name', w)
    if m:
        return sum(1 for s in p.bench if m.group(1) in s.card_def["en_name"].lower())
    m = re.fullmatch(r"of your benched pokémon that has a maximum hp of (\d+)", w)
    if m:
        return sum(1 for s in p.bench if s.effective_max_hp(g, ctx.pid) == int(m.group(1)))
    m = re.fullmatch(r"of your benched (.+)", w)
    if m:
        nm = m.group(1).rstrip("s")
        return sum(1 for s in p.bench if s.card_def["en_name"].lower() == nm or s.card_def["en_name"].lower() == m.group(1))
    m = re.fullmatch(r"of your (.+?)'s pokémon in play", w)
    if m:
        return sum(1 for s in H.all_slots(p) if (s.card_def.get("owner") or "").lower() == m.group(1))
    m = re.fullmatch(r"of your (basic|evolution|ancient|stage (\d)|" + "|".join(TYPE_WORDS) + r") pokémon in play", w)
    if m:
        k = m.group(1)
        if k == "basic":
            return sum(1 for s in H.all_slots(p) if s.card_def.get("stage") == "basic")
        if k == "evolution":
            return sum(1 for s in H.all_slots(p) if H.is_evolution(s.card_def))
        if k == "ancient":
            return sum(1 for s in H.all_slots(p) if s.card_def.get("is_ancient"))
        if k.startswith("stage"):
            return sum(1 for s in H.all_slots(p) if s.card_def.get("stage") == f"stage{m.group(2)}")
        return sum(1 for s in H.all_slots(p) if H.is_type(g, s, type_cap(k)))
    m = re.fullmatch(r"stage (\d) pokémon on your bench", w)
    if m:
        return sum(1 for s in p.bench if s.card_def.get("stage") == f"stage{m.group(1)}")
    m = re.fullmatch(r"of your pokémon in play that has the (.+?) attack", w)
    if m:
        return sum(1 for s in H.all_slots(p) if any(x.get("en_name", "").lower() == m.group(1) for x in (s.card_def.get("attacks") or [])))
    m = re.fullmatch(r"of your (.+?) and (.+?) in play", w)
    if m:
        names = {m.group(1), m.group(2)}
        return sum(1 for s in H.all_slots(p) if s.card_def["en_name"].lower() in names)
    m = re.fullmatch(r'pokémon in play that has "(.+?)" or "(.+?)" in its name', w)
    if m:
        return sum(1 for pl in g.players for s in H.all_slots(pl) if m.group(1) in s.card_def["en_name"].lower() or m.group(2) in s.card_def["en_name"].lower())
    m = re.fullmatch(r'of your pokémon that has "(.+?)" in its name that has any damage counters on it', w)
    if m:
        return sum(1 for s in H.all_slots(p) if m.group(1) in s.card_def["en_name"].lower() and s.damage > 0)
    if w in ("of your opponent's pokémon ex and pokémon v in play", "of your opponent's pokémon ex in play"):
        return sum(1 for s in H.all_slots(opp) if s.card_def.get("is_ex"))
    if w == "of your opponent's pokémon in play that has an ability":
        return sum(1 for s in H.all_slots(opp) if H.card_has_ability(s.card_def))
    if w == "of your evolution pokémon in play":
        return sum(1 for s in H.all_slots(p) if H.is_evolution(s.card_def))

    if w in ("prize card your opponent has taken",):
        return opp.prizes_taken
    if w == "prize card you have taken":
        return p.prizes_taken
    if w == "prize card your opponent took during their last turn":
        return g.prizes_taken_on_turn.get(1 - ctx.pid, {}).get(g.turn_number - 1, 0)

    if w == "card in your opponent's hand":
        return len(opp.hand)
    if w == "card in your hand":
        return len(p.hand)
    m = re.fullmatch(r"(?:\w+) in your opponent's active pokémon's retreat cost", w)
    if m and d:
        return d.effective_retreat_cost(g, 1 - ctx.pid)

    m = re.fullmatch(r"(basic )?(?:" + T_RE + r" )?energy card in (your|your opponent's) discard pile", w)
    if m:
        pile = p.discard if m.group(3) == "your" else opp.discard
        et = type_cap(m.group(2))
        return sum(1 for x in pile if CARDS[x["card_id"]]["category"] == "energy"
                   and (not m.group(1) or CARDS[x["card_id"]].get("subtype") == "basic")
                   and (et is None or CARDS[x["card_id"]].get("energy_type") == et))
    if w == "item card in your opponent's discard pile":
        return sum(1 for x in opp.discard if CARDS[x["card_id"]].get("subtype") == "item")
    if w == "ancient card in your discard pile":
        return sum(1 for x in p.discard if CARDS[x["card_id"]].get("is_ancient"))
    m = re.fullmatch(r'supporter card that has "(.+?)" in its name in your discard pile', w)
    if m:
        return sum(1 for x in p.discard if CARDS[x["card_id"]].get("subtype") == "supporter" and m.group(1) in CARDS[x["card_id"]]["en_name"].lower())
    m = re.fullmatch(r"(.+?) card in your discard pile", w)
    if m:
        return sum(1 for x in p.discard if CARDS[x["card_id"]]["en_name"].lower() == m.group(1))
    m = re.fullmatch(r"pokémon in your discard pile that has the (.+?) attack", w)
    if m:
        return sum(1 for x in p.discard if any(at.get("en_name", "").lower() == m.group(1) for at in (CARDS[x["card_id"]].get("attacks") or [])))

    if w in ("pokémon tool attached to all pokémon",):
        return sum(1 for pl in g.players for s in H.all_slots(pl) if s.attached_tool)
    if w == "pokémon tool attached to all of your pokémon":
        return sum(1 for s in H.all_slots(p) if s.attached_tool)
    if w == "special condition affecting your opponent's active pokémon" and d:
        return len(d.statuses)
    m = re.fullmatch(r"(\w+) you have in play", w)
    if m:
        return sum(1 for s in H.all_slots(p) if s.card_def["en_name"].lower() == m.group(1))
    m = re.fullmatch(T_RE + r" pokémon you have in play", w)
    if m:
        return sum(1 for s in H.all_slots(p) if H.is_type(g, s, type_cap(m.group(1))))
    return None


# =============================================================================
# Sentence handlers
# =============================================================================
def opp_target_pool(ctx: AtkCtx, phrase: str):
    """Returns ('one'|'all'|'multi', slots, n) for a target phrase about the opponent."""
    g = ctx.game
    ph = phrase.strip()
    m = re.fullmatch(r"(\d+|each) of your opponent's (benched )?pokémon(.*)", ph)
    if not m:
        return None
    qty, benched, rest = m.group(1), bool(m.group(2)), m.group(3).strip()
    pred = None
    if rest.startswith("ex or benched pokémon v") or rest.startswith("ex and pokémon v") or rest == "ex":
        pred = lambda s: bool(s.card_def.get("is_ex"))
    elif rest == "that has any damage counters on it":
        pred = lambda s: s.damage > 0
    elif rest == "that has any special energy attached":
        pred = lambda s: bool(H.special_energy_names(s))
    pool = ctx.opp_slots(bench_only=benched, pred=pred)
    if qty == "each":
        return ("all", pool, len(pool))
    n = int(qty)
    if n == 1:
        return ("one", pool, 1)
    return ("multi", pool, n)


def do_targeted_damage(ctx: AtkCtx, amount: int, phrase: str, per_target=None) -> bool:
    ph = phrase.strip()
    g = ctx.game
    if ph in ("your opponent's active pokémon", "the new active pokémon"):
        ctx.dmg += amount
        return True
    if ph == "itself":
        if not ctx.dry:
            ctx.attacker.damage += amount
            ctx.note(f"반동 {amount}")
        return True
    if ph == "each of your benched pokémon":
        for b in ctx.p.bench:
            if not ctx.dry and not b.card_def.get("is_tera"):
                b.damage += amount
        ctx.note(f"내 벤치 전원 {amount}")
        return True
    m = re.fullmatch(r"(\d+) of your benched pokémon", ph)
    if m:
        pool = list(ctx.p.bench)
        for _ in range(int(m.group(1))):
            t = ctx.pick_own(f"💥 {amount} 데미지를 받을 내 벤치 포켓몬 선택", pool, prefer="weak")
            if t:
                pool = [x for x in pool if x is not t]
                if not ctx.dry and not t.card_def.get("is_tera"):
                    t.damage += amount
        return True
    if ph == "each benched pokémon (both yours and your opponent's)" or ph == "each benched pokémon":
        for b in ctx.opp.bench:
            ctx.damage_other(b, amount)
        for b in ctx.p.bench:
            if not ctx.dry and not b.card_def.get("is_tera"):
                b.damage += amount
        return True
    if ph.startswith("each benched pokémon that has any damage counters on it"):
        for pl in (ctx.opp, ctx.p):
            for b in [x for x in pl.bench if x.damage > 0]:
                if pl is ctx.opp:
                    ctx.damage_other(b, amount)
                elif not ctx.dry and not b.card_def.get("is_tera"):
                    b.damage += amount
        return True
    if ph.startswith("each pokémon that has any damage counters on it"):
        if ctx.defender and ctx.defender.damage > 0:
            ctx.dmg += amount
        for b in [x for x in ctx.opp.bench if x.damage > 0]:
            ctx.damage_other(b, amount)
        for s in [x for x in H.all_slots(ctx.p) if x.damage > 0 and x is not ctx.attacker]:
            if not ctx.dry:
                s.damage += amount
        return True
    m = re.fullmatch(r"each of your (.+?) and (.+)", ph)
    if m and "opponent" not in ph:
        names = {m.group(1).strip(), m.group(2).strip()}
        for s in H.all_slots(ctx.p):
            if s.card_def["en_name"].lower() in names and not ctx.dry:
                s.damage += amount
        return True
    info = opp_target_pool(ctx, ph)
    if info is None:
        return False
    kind, pool, n = info
    if kind == "all":
        for s in pool:
            amt = per_target(s) if per_target else amount
            if s is ctx.opp.active:
                ctx.dmg += amt
            else:
                ctx.damage_other(s, amt)
        ctx.note(f"상대 {len(pool)}마리에게 {amount}")
        return True
    picks = []
    remaining = list(pool)
    for _ in range(n):
        t = ctx.pick_opp(f"💥 {amount} 데미지를 줄 상대 포켓몬 선택", remaining,
                         value_fn=(lambda s: per_target(s)) if per_target else (lambda s: amount))
        if t is None:
            break
        picks.append(t)
        remaining = [x for x in remaining if x is not t]
    for t in picks:
        amt = per_target(t) if per_target else amount
        if t is ctx.opp.active:
            ctx.dmg += amt
            if ctx.atk.get("damage", 0) == 0:
                pass
        else:
            ctx.damage_other(t, amt)
            ctx.note(f"[{t.card_def['name']}]에게 {amt}")
    return True


def do_counters(ctx: AtkCtx, amount: int, phrase: str) -> bool:
    ph = phrase.strip()
    if ph in ("your opponent's active pokémon",):
        ctx.counters(ctx.opp.active, amount)
        ctx.note(f"데미지 카운터 {amount // 10}개")
        return True
    if ph == "this pokémon":
        if not ctx.dry:
            ctx.attacker.damage += amount
        return True
    if ph == "the defending pokémon":
        ctx.counters(ctx.defender, amount)
        return True
    if ph in ("each of your opponent's pokémon",):
        for s in H.all_slots(ctx.opp):
            ctx.counters(s, amount)
        return True
    if ph == "each of your opponent's pokémon that has any damage counters on it":
        for s in [x for x in H.all_slots(ctx.opp) if x.damage > 0]:
            ctx.counters(s, amount)
        return True
    if ph.startswith("each pokémon that has an ability"):
        for pl in ctx.game.players:
            for s in H.all_slots(pl):
                if H.card_has_ability(s.card_def):
                    if pl is ctx.opp:
                        ctx.counters(s, amount)
                    elif not ctx.dry:
                        s.damage += amount
        return True
    if ph in ("your opponent's benched pokémon in any way you like", "your opponent's pokémon in any way you like"):
        pool = ctx.opp_slots(bench_only="benched" in ph)
        distribute_counters(ctx, amount, pool)
        return True
    info = opp_target_pool(ctx, ph)
    if info is None:
        return False
    kind, pool, n = info
    if kind == "all":
        for s in pool:
            ctx.counters(s, amount)
        return True
    remaining = list(pool)
    for _ in range(n):
        t = ctx.pick_opp(f"🎯 데미지 카운터 {amount // 10}개를 올릴 상대 포켓몬 선택", remaining, value_fn=lambda s: amount)
        if t is None:
            break
        remaining = [x for x in remaining if x is not t]
        ctx.counters(t, amount)
        ctx.note(f"[{t.card_def['name']}]에 카운터 {amount // 10}개")
    return True


def distribute_counters(ctx: AtkCtx, amount: int, pool: list) -> None:
    if ctx.dry or not pool:
        return
    left = amount
    for s in sorted(pool, key=lambda x: x.current_hp(ctx.game, 1 - ctx.pid)):
        if left <= 0:
            break
        need = max(10, s.current_hp(ctx.game, 1 - ctx.pid))
        put = min(left, need)
        ctx.counters(s, put)
        left -= put
    if left > 0:
        ctx.counters(pool[0], left)
    ctx.note(f"데미지 카운터 {amount // 10}개 분배")


def remove_energy(ctx: AtkCtx, sl, owner: int, n: Optional[int], etype: Optional[str] = None, basic=False, special=False) -> int:
    """Discards n (None=all) matching Energy from a slot. Returns count."""
    if sl is None:
        return 0
    pool = []
    for e in sl.attached_energies:
        cd = CARDS[e["card_id"]]
        if basic and cd.get("subtype") != "basic":
            continue
        if special and cd.get("subtype") != "special":
            continue
        if etype and etype not in ctx.game.effective_energy_provides(sl, e) and "Any" not in ctx.game.effective_energy_provides(sl, e):
            continue
        pool.append(e)
    if n is not None:
        # Prefer discarding special/odd energies last for own Pokémon, first for opponent
        if owner == ctx.pid:
            pool.sort(key=lambda e: 0 if CARDS[e["card_id"]].get("subtype") == "basic" else 1)
        else:
            pool.sort(key=lambda e: 0 if CARDS[e["card_id"]].get("subtype") == "special" else 1)
        pool = pool[:n]
    ctx.discard_from_slot(sl, pool, owner)
    return len(pool)


def attach_energies(ctx: AtkCtx, cards: list, target_phrase: str, source: str) -> int:
    """Attaches the given energy instances (already removed from source) per a target phrase."""
    if ctx.dry or not cards:
        return 0
    g = ctx.game
    tp = target_phrase.strip()
    own = H.all_slots(ctx.p)
    if tp in ("this pokémon",):
        targets = [ctx.attacker]
    elif tp.startswith("each of your benched pokémon"):
        targets = list(ctx.p.bench)
    elif "benched" in tp:
        m = re.search(r"benched (" + "|".join(TYPE_WORDS) + r") pokémon", tp)
        targets = [b for b in ctx.p.bench if not m or H.is_type(g, b, type_cap(m.group(1)))] or list(ctx.p.bench)
    elif "tera pokémon" in tp:
        targets = [s for s in own if s.card_def.get("is_tera")]
    elif "future pokémon" in tp:
        targets = [s for s in own if s.card_def.get("is_future")]
    else:
        m = re.search(r"your (" + "|".join(TYPE_WORDS) + r") pokémon", tp)
        targets = [s for s in own if not m or H.is_type(g, s, type_cap(m.group(1)))]
    if not targets:
        targets = [ctx.attacker] if "this pokémon" in tp or not ctx.p.bench else list(ctx.p.bench)
    single = tp.startswith("1 of") or tp.startswith("it to 1")
    if single and len(targets) > 1:
        t = ctx.pick_own("⚡ 에너지를 붙일 내 포켓몬 선택", targets, prefer="energy")
        targets = [t] if t else targets[:1]
    i = 0
    for c in cards:
        targets[i % len(targets)].attached_energies.append(c)
        i += 1
    ctx.note(f"에너지 {len(cards)}장 부착")
    return len(cards)


def take_from(pile: list, pred, n: Optional[int]) -> list:
    picked = []
    for c in list(pile):
        if n is not None and len(picked) >= n:
            break
        if pred(CARDS[c["card_id"]]):
            picked.append(c)
    uids = {c["uid"] for c in picked}
    pile[:] = [c for c in pile if c["uid"] not in uids]
    return picked


def bench_space(ctx: AtkCtx, pid=None) -> int:
    pid = ctx.pid if pid is None else pid
    return ctx.game.max_bench_size(pid) - len(ctx.game.players[pid].bench)


def put_on_bench(ctx: AtkCtx, cards: list, pid=None) -> int:
    pid = ctx.pid if pid is None else pid
    pl = ctx.game.players[pid]
    n = 0
    for c in cards:
        if len(pl.bench) >= ctx.game.max_bench_size(pid):
            pl.hand.append(c)
            continue
        pl.bench.append(ctx.game.new_slot(c))
        n += 1
    return n


def devolve(ctx: AtkCtx, sl, owner: int, to: str = "hand") -> bool:
    if ctx.dry or sl is None or len(sl.stack) < 2:
        return False
    if owner != ctx.pid and ctx.opp_blocked(sl):
        return False
    top = sl.stack.pop()
    prev = sl.stack[-1]
    sl.uid = prev["uid"]
    sl.card_id = prev["card_id"]
    sl.clear_combat_effects()
    pl = ctx.game.players[owner]
    if to == "deck":
        pl.deck.append(top)
        ctx.game.rng.shuffle(pl.deck)
    else:
        pl.hand.append(top)
    ctx.note(f"[{CARDS[top['card_id']]['name']}] 퇴화")
    return True


def evolve_from_deck(ctx: AtkCtx, sl) -> bool:
    if ctx.dry or sl is None:
        return False
    en = sl.card_def["en_name"]
    evo = next((c for c in ctx.p.deck if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("evolves_from") == en), None)
    if not evo:
        return False
    ctx.p.deck = [c for c in ctx.p.deck if c["uid"] != evo["uid"]]
    sl.evolve(evo, ctx.game.turn_number)
    ctx.game.rng.shuffle(ctx.p.deck)
    ctx.note(f"[{CARDS[evo['card_id']]['name']}](으)로 진화")
    from engine.effect_interpreter import trigger_on_evolve_ability
    trigger_on_evolve_ability(ctx.game, ctx.pid, sl)
    return True


def queue_post_switch_self(ctx: AtkCtx, pred=None, optional=False):
    if ctx.dry or not ctx.p.bench:
        return
    g = ctx.game
    pid = ctx.pid

    def run(_final):
        p = g.players[pid]
        targets = [
            {"target": f"bench:{i}", "name": b.card_def["name"], "card_id": b.card_id, "damage": b.damage,
             "max_hp": b.effective_max_hp(g, pid)}
            for i, b in enumerate(p.bench) if pred is None or pred(b)
        ]
        if targets and p.active is ctx.attacker:
            g.pending_prompts.append({
                "pid": pid, "type": "choose_own_pokemon", "effect": "switch_item",
                "title": "🔄 기술 효과: 이 포켓몬과 교체할 벤치 포켓몬을 선택하세요", "targets": targets,
            })
    ctx.post.append(run)


def queue_post_opp_switch_out(ctx: AtkCtx):
    if ctx.dry or not ctx.opp.bench:
        return
    g = ctx.game
    opid = 1 - ctx.pid
    defender = ctx.defender

    def run(_final):
        op = g.players[opid]
        if op.active is not defender or not op.bench or H.attack_effects_blocked(g, ctx.pid, defender):
            return
        g.pending_prompts.append({
            "pid": opid, "type": "choose_own_pokemon", "effect": "switch_item",
            "title": "🔄 상대 기술 효과: 배틀필드로 내보낼 벤치 포켓몬을 선택하세요",
            "targets": [{"target": f"bench:{i}", "name": b.card_def["name"], "card_id": b.card_id, "damage": b.damage,
                         "max_hp": b.effective_max_hp(g, opid)} for i, b in enumerate(op.bench)],
        })
    ctx.post.append(run)


def gust_now(ctx: AtkCtx, pred=None, confuse=False) -> bool:
    pool = ctx.opp_slots(bench_only=True, pred=pred)
    t = ctx.pick_opp("🎯 배틀필드로 끌어낼 상대 벤치 포켓몬 선택", pool)
    if t is None:
        return False
    if ctx.dry:
        ctx.defender = t
        return True
    idx = ctx.opp.bench.index(t)
    old = ctx.opp.active
    if old:
        old.clear_combat_effects()
    ctx.opp.active = t
    if old:
        ctx.opp.bench[idx] = old
    else:
        ctx.opp.bench.pop(idx)
    ctx.defender = t
    ctx.game.on_active_changed(1 - ctx.pid, old, t)
    ctx.note(f"[{t.card_def['name']}] 끌어냄")
    if confuse:
        ctx.set_status(t, "confused", 1 - ctx.pid)
    return True


def copy_attack(ctx: AtkCtx, attacks: List[Tuple[str, dict]], title: str) -> None:
    if not attacks or ctx.depth >= 2:
        return
    opts = [{"value": str(i), "label": f"{owner} - {a.get('name')} ({a.get('damage_raw') or a.get('damage') or 0})"} for i, (owner, a) in enumerate(attacks)]

    def ai_best():
        best, best_v = 0, -1
        for i, (_, a) in enumerate(attacks):
            sub = AtkCtx(ctx.game, ctx.pid, ctx.attacker, ctx.defender, a, mode="dry", depth=ctx.depth + 1)
            run_text(sub)
            v = 0 if sub.nothing else sub.dmg
            if v > best_v:
                best, best_v = i, v
        return str(best)

    v = ctx.choose("option", title, opts, ai_best, ai_pick=ai_best)
    try:
        idx = int(v)
    except (TypeError, ValueError):
        idx = 0
    owner, chosen = attacks[max(0, min(idx, len(attacks) - 1))]
    sub = AtkCtx(ctx.game, ctx.pid, ctx.attacker, ctx.defender, chosen, choices=ctx.choices, mode=ctx.mode, depth=ctx.depth + 1)
    sub.sent_idx = 1000 * (ctx.depth + 1)
    run_text(sub)
    ctx.dmg = 0 if sub.nothing else sub.dmg
    ctx.notes.extend(sub.notes)
    ctx.notes.append(f"[{chosen.get('name')}] 사용!")
    ctx.post.extend(sub.post)
    ctx.missing.extend(sub.missing)
    ctx.ignore_weak |= sub.ignore_weak
    ctx.ignore_res |= sub.ignore_res
    ctx.extra_prizes += sub.extra_prizes


# -----------------------------------------------------------------------------
# Lingering effects
# -----------------------------------------------------------------------------
def opp_next(ctx: AtkCtx):
    t = ctx.game.turn_number
    return t + 1, t + 1


def my_next(ctx: AtkCtx):
    t = ctx.game.turn_number
    return t + 2, t + 2


def add_eff(ctx: AtkCtx, sl, kind, window, **data):
    if ctx.dry or sl is None:
        return
    if sl is not ctx.attacker and H.owner_pid(ctx.game, sl) != ctx.pid and ctx.opp_blocked(sl):
        return
    H.add_slot_effect(ctx.game, sl, kind, window[0], window[1], **data)


def handle_lingering(ctx: AtkCtx, s: str) -> bool:
    g = ctx.game
    a, d = ctx.attacker, ctx.defender
    m = re.fullmatch(r"during your opponent's next turn, (?:the defending pokémon|that pokémon) can't (retreat|attack|use attacks)", s)
    if m:
        add_eff(ctx, d, "cant_retreat" if m.group(1) == "retreat" else "cant_attack", opp_next(ctx))
        ctx.note("다음 상대 차례 " + ("후퇴 불가" if m.group(1) == "retreat" else "공격 불가"))
        return True
    if s == "if the defending pokémon is a basic pokémon, it can't attack during your opponent's next turn":
        if d and d.card_def.get("stage") == "basic":
            add_eff(ctx, d, "cant_attack", opp_next(ctx))
        return True
    m = re.fullmatch(r"during your opponent's next turn, attacks used by the defending pokémon do (\d+) less damage.*", s)
    if m:
        add_eff(ctx, d, "atk_minus", opp_next(ctx), amount=int(m.group(1)))
        ctx.note(f"상대 기술 데미지 -{m.group(1)}")
        return True
    m = re.fullmatch(r"during your opponent's next turn, this pokémon takes (\d+) (less|more) damage from attacks( from evolution pokémon)?.*", s)
    if m:
        kind = "take_less" if m.group(2) == "less" else "take_more"
        add_eff(ctx, a, kind, opp_next(ctx), amount=int(m.group(1)), cond="from_evolution" if m.group(3) else None)
        ctx.note(f"다음 상대 차례 받는 데미지 {'-' if kind == 'take_less' else '+'}{m.group(1)}")
        return True
    m = re.fullmatch(r"during your next turn, the defending pokémon takes (\d+) more damage from attacks.*", s)
    if m:
        add_eff(ctx, d, "take_more", (g.turn_number + 2, g.turn_number + 2), amount=int(m.group(1)))
        return True
    m = re.fullmatch(r"during your opponent's next turn, prevent all damage (from and effects of attacks |from attacks )?done to (this pokémon|each of your future pokémon)(?: by attacks)?(.*)", s)
    if m:
        rest = m.group(3).strip()
        cond = "all"
        mm = re.match(r"if that damage is (\d+) or less", rest)
        if mm:
            cond = f"le:{mm.group(1)}"
        elif rest.startswith("from basic non-"):
            cond = "from_basic_non:" + type_cap(rest.split("non-")[1].split()[0])
        elif rest.startswith("from basic"):
            cond = "from_basic"
        elif rest.startswith("from evolution"):
            cond = "from_evolution"
        elif rest.startswith("from ancient"):
            cond = "from_ancient"
        elif rest.startswith("from burned"):
            cond = "from_burned"
        elif rest.startswith("from pokémon that have an ability"):
            cond = "from_ability"
        elif rest.startswith("from pokémon ex"):
            cond = "from_ex"
        targets = [a] if m.group(2) == "this pokémon" else [x for x in H.all_slots(ctx.p) if x.card_def.get("is_future")]
        for t in targets:
            add_eff(ctx, t, "prevent", opp_next(ctx), cond=cond, effects=bool(m.group(1) and "effects" in m.group(1)))
        ctx.note("다음 상대 차례 데미지 방지")
        return True
    if s == "during your opponent's next turn, prevent all damage from attacks done to this pokémon":
        add_eff(ctx, a, "prevent", opp_next(ctx), cond="all")
        return True
    m = re.fullmatch(r"during your next turn, this pokémon can't (attack|use attacks|retreat|use (.+))", s)
    if m:
        if m.group(1) in ("attack", "use attacks"):
            add_eff(ctx, a, "cant_attack", my_next(ctx))
            ctx.note("다음 내 차례 공격 불가")
        elif m.group(1) == "retreat":
            add_eff(ctx, a, "cant_retreat", my_next(ctx))
        else:
            add_eff(ctx, a, "disabled_attack", my_next(ctx), name=_attack_en_name(a, m.group(2)))
            ctx.note(f"다음 차례 [{m.group(2)}] 사용 불가")
        return True
    m = re.fullmatch(r"this pokémon can't use (.+?) again until it leaves the active spot", s)
    if m:
        add_eff(ctx, a, "disabled_attack", (g.turn_number + 1, g.turn_number + 999), name=_attack_en_name(a, m.group(1)))
        return True
    if s == "during your next turn, your pokémon can't attack":
        if not ctx.dry:
            H.add_player_effect(g, ctx.pid, "no_attack", g.turn_number + 2, g.turn_number + 2)
        return True
    m = re.fullmatch(r"during your next turn, attacks used by this pokémon do (\d+) more damage.*", s)
    if m:
        add_eff(ctx, a, "next_atk_boost", my_next(ctx), amount=int(m.group(1)))
        return True
    m = re.fullmatch(r"during your next turn, this pokémon's (.+?) attack does (\d+) more damage.*", s)
    if m:
        add_eff(ctx, a, "next_atk_boost", my_next(ctx), amount=int(m.group(2)), attack=_attack_en_name(a, m.group(1)))
        return True
    m = re.fullmatch(r"during your next turn, this pokémon's (.+?) attack's base damage is (\d+)", s)
    if m:
        en = _attack_en_name(a, m.group(1))
        base = next((x.get("damage", 0) for x in (a.card_def.get("attacks") or []) if x.get("en_name") == en), 0)
        add_eff(ctx, a, "next_atk_boost", my_next(ctx), amount=int(m.group(2)) - int(base or 0), attack=en)
        return True
    m = re.fullmatch(r"during your opponent's next turn, if the defending pokémon tries to use an attack, your opponent flips (a coin|\d+ coins)", s)
    if m:
        add_eff(ctx, d, "attack_coin_fail", opp_next(ctx), coins=1 if m.group(1) == "a coin" else int(m.group(1).split()[0]))
        ctx.stop_after_fail_clause = True
        return True
    if s in ("if tails, that attack doesn't happen", "if either of them is tails, that attack doesn't happen"):
        return True
    m = re.fullmatch(r"during your opponent's next turn, (?:they|your opponent) can't play any (item|supporter|stadium) cards from their hand", s)
    if m:
        if not ctx.dry:
            if m.group(1) == "item":
                g.item_lock_until_turn[1 - ctx.pid] = g.turn_number + 1
            else:
                H.add_player_effect(g, 1 - ctx.pid, f"{m.group(1)}_lock", g.turn_number + 1, g.turn_number + 1)
        ctx.note(f"상대 다음 차례 {'아이템' if m.group(1) == 'item' else '서포터' if m.group(1) == 'supporter' else '스타디움'} 사용 불가")
        return True
    m = re.fullmatch(r"your opponent can't play any (supporter|stadium) cards from their hand during their next turn", s)
    if m:
        if not ctx.dry:
            H.add_player_effect(g, 1 - ctx.pid, f"{m.group(1)}_lock", g.turn_number + 1, g.turn_number + 1)
        return True
    if s == "during your opponent's next turn, they can't play any pokémon from their hand to evolve their pokémon":
        if not ctx.dry:
            H.add_player_effect(g, 1 - ctx.pid, "evolve_lock", g.turn_number + 1, g.turn_number + 1)
        return True
    if s.startswith("during your opponent's next turn, whenever they try to use a trainer card from their hand"):
        if not ctx.dry:
            H.add_player_effect(g, 1 - ctx.pid, "trainer_flip", g.turn_number + 1, g.turn_number + 1)
        return True
    if s == "if tails, your opponent discards that trainer card instead of using it":
        return True
    m = re.fullmatch(r"during your opponent's next turn, whenever they attach an energy card from their hand to the defending pokémon, place (\d+) damage counters on that pokémon", s)
    if m:
        add_eff(ctx, d, "energy_attach_counters", opp_next(ctx), amount=10 * int(m.group(1)))
        return True
    if s == "during your opponent's next turn, if they attach an energy card from their hand to the defending pokémon, their turn ends":
        add_eff(ctx, d, "energy_attach_ends_turn", opp_next(ctx))
        return True
    if s in ("during your opponent's next turn, energy can't be attached from your opponent's hand to the defending pokémon",
             "during your opponent's next turn, energy cards can't be attached from your opponent's hand to that pokémon"):
        add_eff(ctx, d, "no_energy_attach", opp_next(ctx))
        return True
    m = re.fullmatch(r"during your opponent's next turn, if this pokémon is damaged by an attack \(even if (?:this pokémon|it) is knocked out\), (?:put|place) (\d+) damage counters on the attacking pokémon", s)
    if m:
        add_eff(ctx, a, "retaliate", opp_next(ctx), amount=10 * int(m.group(1)))
        return True
    if s.startswith("during your opponent's next turn, if this pokémon is damaged by an attack") and "equal to the damage done" in s:
        add_eff(ctx, a, "retaliate", opp_next(ctx), mirror=True)
        return True
    if s == "at the end of your opponent's next turn, discard the defending pokémon and all attached cards":
        add_eff(ctx, d, "eot_discard", opp_next(ctx))
        return True
    if s == "at the end of your opponent's next turn, the defending pokémon will be knocked out":
        add_eff(ctx, d, "eot_ko", opp_next(ctx))
        return True
    m = re.fullmatch(r"at the end of your opponent's next turn, put (\d+) damage counters on the defending pokémon", s)
    if m:
        add_eff(ctx, d, "eot_counters", opp_next(ctx), amount=10 * int(m.group(1)))
        return True
    m = re.fullmatch(r"(?:the defending pokémon's weakness is now " + T_RE + r" until the end of your next turn|until the end of your next turn, the defending pokémon's weakness is now " + T_RE + r")", s)
    if m:
        add_eff(ctx, d, "weakness_override", (g.turn_number, g.turn_number + 2), type=type_cap(m.group(1) or m.group(2)))
        return True
    if s == "during your opponent's next turn, this pokémon has no weakness":
        add_eff(ctx, a, "no_weakness", opp_next(ctx))
        return True
    m = re.fullmatch(r"during your opponent's next turn, attacks used by the defending pokémon cost (\w+) more, and its retreat cost is (\w+) more", s)
    if m:
        add_eff(ctx, d, "cost_more", opp_next(ctx), attack=1, retreat=1)
        return True
    m = re.fullmatch(r"during your next turn, if the defending pokémon is knocked out, take (\d+) more prize cards?", s)
    if m:
        add_eff(ctx, d, "ko_bonus_prize", my_next(ctx), amount=int(m.group(1)))
        return True
    m = re.fullmatch(r"during your opponent's next turn, pokémon that have (\d+) or less energy attached can't attack", s)
    if m:
        if not ctx.dry:
            H.add_player_effect(g, 1 - ctx.pid, "low_energy_cant_attack", g.turn_number + 1, g.turn_number + 1, n=int(m.group(1)))
        return True
    m = re.fullmatch(r"during pokémon checkup, (?:place|put) (\d+) damage counters on that pokémon instead of (\d+)", s)
    if m:
        kind = "burn_counters" if ctx.last_status == "burned" else "poison_counters"
        add_eff(ctx, d, kind, (g.turn_number, g.turn_number + 999), amount=10 * int(m.group(1)))
        return True
    m = re.fullmatch(r"put (\d+) damage counters instead of (\d+) on that pokémon for this special condition", s)
    if m:
        add_eff(ctx, d, "poison_counters", (g.turn_number, g.turn_number + 999), amount=10 * int(m.group(1)))
        return True
    m = re.fullmatch(r"choose 1 of your opponent's active pokémon's attacks", s)
    if m and d:
        atks = [x for x in (d.card_def.get("attacks") or [])]
        if atks:
            opts = [{"value": str(i), "label": x.get("name")} for i, x in enumerate(atks)]
            best = max(range(len(atks)), key=lambda i: atks[i].get("damage") or 0)
            v = ctx.choose("option", "🚫 다음 상대 차례에 봉인할 상대 배틀 포켓몬의 기술 선택", opts, str(best))
            try:
                ctx.sealed_attack = atks[int(v)].get("en_name")
            except (TypeError, ValueError):
                ctx.sealed_attack = atks[best].get("en_name")
        return True
    if s == "during your opponent's next turn, that pokémon can't use that attack":
        if getattr(ctx, "sealed_attack", None):
            add_eff(ctx, d, "disabled_attack", opp_next(ctx), name=ctx.sealed_attack)
        return True
    if s.startswith("if your opponent's pokémon is knocked out by damage from this attack, during your opponent's next turn, prevent all damage from and effects of attacks done to this pokémon"):
        if not ctx.dry:
            att, dfd = a, d

            def run(_final, att=att, dfd=dfd):
                if dfd and dfd.current_hp(g, 1 - ctx.pid) <= 0:
                    H.add_slot_effect(g, att, "prevent", g.turn_number + 1, g.turn_number + 1, cond="all", effects=True)
            ctx.post.append(run)
        return True
    return False


def _attack_en_name(sl, ko_or_en_lower: str) -> str:
    for x in (sl.card_def.get("attacks") or []):
        if x.get("en_name", "").lower() == ko_or_en_lower.lower():
            return x.get("en_name")
    return ko_or_en_lower.title()


# -----------------------------------------------------------------------------
# Main effect dispatcher
# -----------------------------------------------------------------------------
def handle_effect(ctx: AtkCtx, s: str) -> bool:
    g, p, opp, a = ctx.game, ctx.p, ctx.opp, ctx.attacker
    d = ctx.defender
    s = s.strip().rstrip(".").strip()
    if not s:
        return True
    if s.startswith("then, ") and not s.startswith("then, shuffle"):
        s = s[6:]
    s = re.sub(r"each of (\d+) of your opponent's", r"\1 of your opponent's", s)
    # Rules text that is enforced elsewhere (attack legality / cost hooks)
    if (s.startswith("if you go first, you can use this attack during your first turn")
            or s.startswith("if you go second, you can't use this attack during your first turn")
            or s.startswith("you can use this attack only if")
            or re.fullmatch(r"if 1 of your pokémon used .+? during your last turn, this attack can't be used", s)
            or s.startswith("if this pokémon is affected by a special condition, ignore all energy")
            or s.startswith("if this pokémon has any damage counters on it, this attack can be used for")
            or s == "if this pokémon is no longer your active pokémon, this effect ends"
            or s.startswith("any attached cards, damage counters, special conditions, turns in play")):
        return True
    if handle_lingering(ctx, s):
        return True

    # ---------------------------------------------------------- damage core
    if s == "this attack does nothing":
        ctx.nothing = True
        ctx.stop = True
        return True
    m = re.fullmatch(r"this attack does (\d+) (more |less )?damage for each (.+)", s)
    if m and not re.search(r" to (?:\d+|each) of", m.group(3)):
        per = int(m.group(1))
        cnt = count_of(ctx, m.group(3))
        if cnt is None:
            return False
        if m.group(2) == "more ":
            ctx.dmg += per * cnt
        elif m.group(2) == "less ":
            ctx.dmg = max(0, ctx.dmg - per * cnt)
        else:
            ctx.dmg = per * cnt
        if cnt:
            ctx.note(f"{per}×{cnt}")
        return True
    m = re.fullmatch(r"this attack does (\d+) more damage", s)
    if m:
        ctx.dmg += int(m.group(1))
        ctx.note(f"+{m.group(1)}")
        return True
    m = re.fullmatch(r"this attack does (\d+) more damage, and discard all energy from this pokémon", s)
    if m:
        ctx.dmg += int(m.group(1))
        remove_energy(ctx, a, ctx.pid, None)
        return True
    m = re.fullmatch(r"this attack's base damage is (\d+)", s)
    if m:
        ctx.dmg = int(m.group(1))
        return True
    if s == "this attack does that much more damage":
        ctx.dmg += g.last_damage_taken.get(id(a), 0)
        return True
    m = re.fullmatch(r"you may do (\d+) more damage", s)
    if m:
        ok = ctx.yes_no(f"💥 {m.group(1)} 데미지를 추가할까요?", ai_default=a.current_hp(g, ctx.pid) > int(m.group(1)) + 30)
        ctx.did = ok
        if ok:
            ctx.dmg += int(m.group(1))
        return True
    m = re.fullmatch(r"this attack (?:also )?does (\d+) damage to (\d+) of your opponent's (benched )?pokémon for each (.+)", s)
    if m:
        per = int(m.group(1))
        what = m.group(4)
        if what in ("damage counter on that pokémon",):
            return do_targeted_damage(ctx, 0, f"{m.group(2)} of your opponent's {m.group(3) or ''}pokémon", per_target=lambda t: per * (t.damage // 10))
        cnt = count_of(ctx, what)
        if cnt is None:
            return False
        return do_targeted_damage(ctx, per * cnt, f"{m.group(2)} of your opponent's {m.group(3) or ''}pokémon")
    m = re.fullmatch(r"this attack (?:also )?does (\d+) damage to each of your opponent's benched pokémon for each (.+)", s)
    if m:
        cnt = count_of(ctx, m.group(2))
        if cnt is None:
            return False
        return do_targeted_damage(ctx, int(m.group(1)) * cnt, "each of your opponent's benched pokémon")
    m = re.fullmatch(r"this attack (?:also )?does (\d+) damage to (.+)", s)
    if m and do_targeted_damage(ctx, int(m.group(1)), m.group(2)):
        return True
    m = re.fullmatch(r"this attack does (\d+) damage to your opponent's active pokémon for each tails", s)
    if m:
        ctx.dmg = int(m.group(1)) * ctx.tails
        return True
    m = re.fullmatch(r"(?:this pokémon )?(?:also )?does (\d+) damage to itself( for each damage counter on it)?", s.replace("this pokémon also does", "does").replace("this pokémon does", "does"))
    if m:
        amt = int(m.group(1)) * ((a.damage // 10) if m.group(2) else 1)
        if not ctx.dry:
            ctx.post.append(lambda _f, amt=amt: setattr(a, "damage", a.damage + amt))
        ctx.note(f"반동 {amt}")
        return True
    m = re.fullmatch(r"if you do, this pokémon also does (\d+) damage to itself", s)
    if m:
        if ctx.did and not ctx.dry:
            amt = int(m.group(1))
            ctx.post.append(lambda _f, amt=amt: setattr(a, "damage", a.damage + amt))
        return True
    if s in ("this attack's damage isn't affected by weakness or resistance",
             "this damage isn't affected by weakness or resistance"):
        ctx.ignore_weak = ctx.ignore_res = True
        return True
    if s == "this attack's damage isn't affected by weakness":
        ctx.ignore_weak = True
        return True
    if s == "this attack's damage isn't affected by resistance":
        ctx.ignore_res = True
        return True
    if s.startswith("this attack's damage isn't affected by weakness or resistance, or by any effects on"):
        ctx.ignore_weak = ctx.ignore_res = True
        ctx.ignore_def_effects = True
        return True
    if s == "this attack's damage isn't affected by any effects on your opponent's active pokémon":
        ctx.ignore_def_effects = True
        return True
    m = re.fullmatch(r"apply weakness as x(\d+)", s)
    if m:
        ctx.weak_mult = int(m.group(1))
        return True

    # ---------------------------------------------------------- coins
    if s == "flip a coin":
        ctx.last_flip = ctx.flip()
        ctx.heads, ctx.tails = (1, 0) if ctx.last_flip else (0, 1)
        ctx.note("동전 앞면" if ctx.last_flip else "동전 뒷면")
        return True
    m = re.fullmatch(r"flip (\d+) coins", s)
    if m:
        n = int(m.group(1))
        ctx.heads = ctx.flips(n)
        ctx.tails = n - ctx.heads
        ctx.last_flip = ctx.heads > 0
        ctx.note(f"동전 {n}회 중 앞면 {ctx.heads}")
        return True
    if s == "flip a coin until you get tails":
        h = 0
        while h < 20 and ctx.flip():
            h += 1
        ctx.heads, ctx.tails = h, 1
        ctx.last_flip = h > 0
        ctx.note(f"연속 앞면 {h}회")
        return True
    m = re.fullmatch(r"flip a coin for each (.+)", s)
    if m:
        n = count_of(ctx, m.group(1))
        if n is None:
            return False
        ctx.heads = ctx.flips(n)
        ctx.tails = n - ctx.heads
        ctx.last_flip = ctx.heads > 0
        ctx.note(f"동전 {n}회 중 앞면 {ctx.heads}")
        return True
    if s == "for each of your opponent's pokémon, flip a coin":
        ctx.per_pokemon_flip = True
        return True
    m = re.fullmatch(r"if heads, this attack does (\d+) damage to that pokémon", s)
    if m and getattr(ctx, "per_pokemon_flip", False):
        for t in H.all_slots(opp):
            if ctx.flip():
                if t is opp.active:
                    ctx.dmg += int(m.group(1))
                else:
                    ctx.damage_other(t, int(m.group(1)))
        return True
    m = re.fullmatch(r"your opponent flips a coin for each of their benched pokémon", s)
    if m:
        n = len(opp.bench)
        ctx.heads = ctx.flips(n)
        ctx.tails = n - ctx.heads
        return True

    # ---------------------------------------------------------- conditions
    m = re.fullmatch(r"if (.+?), (.+)", s)
    if m:
        cond_txt, eff_txt = m.group(1), m.group(2)
        # Handle "If heads, X. If tails, Y." and generic conditions
        res = eval_cond(ctx, cond_txt)
        if res is None and cond_txt == "your opponent's pokémon is knocked out by damage from this attack":
            mm = re.fullmatch(r"take (\d+) more prize cards?", eff_txt)
            if mm:
                ctx.extra_prizes += int(mm.group(1))
                return True
        if res is None:
            # Try a longer condition (conditions that contain commas)
            m2 = re.fullmatch(r"if (.+), (.+)", s)
            if m2 and m2.group(1) != cond_txt:
                res = eval_cond(ctx, m2.group(1))
                if res is not None:
                    eff_txt = m2.group(2)
        if res is not None:
            if res:
                if not handle_effect(ctx, eff_txt):
                    return dispatch_compound(ctx, eff_txt)
            return True

    # ---------------------------------------------------------- statuses
    m = re.fullmatch(r"(your opponent's active pokémon|the new active pokémon|this pokémon|both active pokémon|it) (?:is|are) now (.+)", s)
    if m and _status_list(m.group(2)):
        who = m.group(1)
        sts = [w for w in STATUS_WORDS if w in m.group(2)]
        if "affected by that special condition" in m.group(2):
            return True
        ctx.last_status = sts[-1]
        if who == "this pokémon":
            for st in sts:
                ctx.set_status(a, st, ctx.pid)
        elif who == "both active pokémon":
            for st in sts:
                ctx.set_status(a, st, ctx.pid)
                ctx.set_status(opp.active, st, 1 - ctx.pid)
        else:
            for st in sts:
                ctx.set_status(opp.active, st, 1 - ctx.pid)
        return True
    m = re.fullmatch(r"if your opponent's active pokémon is a (\w+) pokémon, it is now (\w+)", s)
    if m:
        if d and H.is_type(g, d, type_cap(m.group(1))):
            ctx.set_status(d, m.group(2), 1 - ctx.pid)
        return True
    if s == "choose a special condition":
        opts = [{"value": st, "label": STATUS_KO[st]} for st in STATUS_WORDS]
        ctx.chosen_status = ctx.choose("option", "🌀 상대 배틀 포켓몬에게 걸 특수 상태 선택", opts, "paralyzed")
        return True
    if s == "your opponent's active pokémon is now affected by that special condition":
        st = getattr(ctx, "chosen_status", None) or "paralyzed"
        ctx.set_status(opp.active, st, 1 - ctx.pid)
        return True
    if s == "this pokémon recovers from all special conditions":
        if not ctx.dry:
            a.clear_statuses()
        return True

    # ---------------------------------------------------------- heal
    m = re.fullmatch(r"heal (\d+|all) damage from (.+)", s)
    if m:
        amt = None if m.group(1) == "all" else int(m.group(1))
        tp = m.group(2)
        if tp == "this pokémon":
            if not ctx.dry:
                h = H.heal_slot(g, ctx.pid, a, amt)
                if h:
                    ctx.note(f"HP {h} 회복")
            return True
        if tp == "it":
            t = getattr(ctx, "last_own_target", None) or a
            if not ctx.dry:
                H.heal_slot(g, ctx.pid, t, amt)
            return True
        if tp.startswith("each of your") or tp.startswith("each pokémon"):
            pool = H.all_slots(p)
            if "benched" in tp:
                pool = list(p.bench)
            if "basic pokémon" in tp:
                pool = [x for x in pool if x.card_def.get("stage") == "basic"]
            if "both yours and your opponent's" in tp or tp.startswith("each pokémon"):
                pool = H.all_slots(p) + H.all_slots(opp)
            if not ctx.dry:
                for x in pool:
                    H.heal_slot(g, H.owner_pid(g, x), x, amt)
            ctx.note("전체 회복")
            return True
        mm = re.fullmatch(r"(\d+) of your (benched )?(?:(" + "|".join(TYPE_WORDS) + r"|ancient) )?pokémon", tp)
        if mm:
            pool = list(p.bench) if mm.group(2) else H.all_slots(p)
            k = mm.group(3)
            if k == "ancient":
                pool = [x for x in pool if x.card_def.get("is_ancient")]
            elif k:
                pool = [x for x in pool if H.is_type(g, x, type_cap(k))]
            pool = [x for x in pool if x.damage > 0] or pool
            t = ctx.pick_own("💖 회복할 내 포켓몬 선택", pool, prefer="damaged")
            ctx.last_own_target = t
            if t and not ctx.dry:
                H.heal_slot(g, ctx.pid, t, amt)
            return True
        return False
    if s == "heal from this pokémon the same amount of damage you did to your opponent's active pokémon":
        if not ctx.dry:
            ctx.post.append(lambda final: H.heal_slot(g, ctx.pid, a, final))
        return True

    # ---------------------------------------------------------- draw
    m = re.fullmatch(r"(?:you may )?draw (\d+|a) cards?", s)
    if m:
        if not ctx.dry:
            n = g._draw_cards(ctx.pid, _n(m.group(1)))
            ctx.note(f"{n}장 드로우")
        return True
    m = re.fullmatch(r"(?:you may )?draw cards until you have (\d+) cards in your hand", s)
    if m:
        if not ctx.dry:
            need = int(m.group(1)) - len(p.hand)
            if need > 0:
                g._draw_cards(ctx.pid, need)
        return True
    m = re.fullmatch(r"draw (\d+) cards from the bottom of your deck", s)
    if m:
        if not ctx.dry:
            for _ in range(int(m.group(1))):
                if p.deck:
                    p.hand.append(p.deck.pop())
        return True
    m = re.fullmatch(r"each player draws (\d+) cards?", s)
    if m:
        if not ctx.dry:
            g._draw_cards(ctx.pid, int(m.group(1)))
            g._draw_cards(1 - ctx.pid, int(m.group(1)))
        return True
    if s == "draw a card for each card in your opponent's hand":
        if not ctx.dry:
            g._draw_cards(ctx.pid, len(opp.hand))
        return True

    # ---------------------------------------------------------- energy discard (self)
    m = re.fullmatch(r"(you may )?discard (all|an|a|\d+|up to \d+|any amount of) ?(basic |special )?(?:" + T_RE + r" )?energy(?: cards?)? from this pokémon", s)
    if m:
        optional, qty, kind, et = m.group(1), m.group(2), m.group(3), type_cap(m.group(4))
        if optional and not ctx.yes_no("⚡ 에너지를 트래쉬할까요?"):
            ctx.did = False
            return True
        if qty == "all":
            n = None
        elif qty.startswith("up to") or qty == "any amount of":
            avail = sum(1 for e in a.attached_energies if (not et or et in g.effective_energy_provides(a, e) or "Any" in g.effective_energy_provides(a, e)))
            mx = avail if qty == "any amount of" else min(avail, int(qty.split()[-1]))
            n = ctx.pick_count("⚡ 이 포켓몬에서 트래쉬할 에너지 수", mx, mx)
        else:
            n = _n(qty)
        if ctx.dry:
            avail = sum(1 for e in a.attached_energies if (not et or et in g.effective_energy_provides(a, e) or "Any" in g.effective_energy_provides(a, e)))
            ctx.discarded = avail if n is None else min(n, avail)
            ctx.did = ctx.discarded > 0
            return True
        cnt = remove_energy(ctx, a, ctx.pid, n, et, basic=kind == "basic ", special=kind == "special ")
        ctx.discarded = cnt
        ctx.did = cnt > 0
        ctx.note(f"에너지 {cnt}장 트래쉬")
        return True
    m = re.fullmatch(r"discard an? (\w+) energy, an? (\w+) energy, and an? (\w+) energy from this pokémon", s)
    if m:
        for t in m.groups():
            remove_energy(ctx, a, ctx.pid, 1, type_cap(t))
        return True
    m = re.fullmatch(r"(you may )?discard (?:all|\d+) energy from this pokémon (?:and|to) have this attack do (\d+) more damage", s)
    if m:
        if ctx.yes_no(f"⚡ 에너지를 트래쉬하고 {m.group(2)} 추가 데미지?"):
            remove_energy(ctx, a, ctx.pid, None)
            ctx.dmg += int(m.group(2))
        return True
    m = re.fullmatch(r"you may discard (\d+) (\w+) energy from this pokémon and (have this attack do (\d+) more damage|make your opponent's active pokémon paralyzed)", s)
    if m:
        need = int(m.group(1))
        et = type_cap(m.group(2))
        if H.count_energy(g, a, et) >= need and ctx.yes_no("⚡ 에너지를 트래쉬하고 효과를 사용할까요?"):
            remove_energy(ctx, a, ctx.pid, need, et)
            if m.group(4):
                ctx.dmg += int(m.group(4))
            else:
                ctx.set_status(opp.active, "paralyzed", 1 - ctx.pid)
        return True

    # ---------------------------------------------------------- energy discard (opponent)
    m = re.fullmatch(r"(for each heads, )?discard (an|a|\d+|all) ((?:" + "|".join(TYPE_WORDS) + r"|special) )?energy from your opponent's active pokémon( ex)?", s)
    if m:
        if m.group(4) and not (d and d.card_def.get("is_ex")):
            return True
        n = ctx.heads if m.group(1) else (None if m.group(2) == "all" else _n(m.group(2)))
        kind = (m.group(3) or "").strip()
        if d and n != 0 and not ctx.opp_blocked(d):
            c = remove_energy(ctx, d, 1 - ctx.pid, n, None if kind in ("", "special") else type_cap(kind), special=kind == "special")
            if c:
                ctx.note(f"상대 에너지 {c}장 트래쉬")
        return True
    m = re.fullmatch(r"(before doing damage, )?discard all pokémon tools( and special energy)? from (your opponent's active pokémon|all of your opponent's pokémon)", s)
    if m:
        targets = [d] if m.group(3) == "your opponent's active pokémon" else H.all_slots(opp)
        for t in targets:
            if t is None or ctx.opp_blocked(t) or ctx.dry:
                continue
            if t.attached_tool:
                opp.discard.append(t.attached_tool)
                t.attached_tool = None
            if m.group(2):
                remove_energy(ctx, t, 1 - ctx.pid, None, special=True)
        ctx.note("상대 도구 트래쉬")
        return True
    if s == "discard all special energy from all of your opponent's pokémon":
        for t in H.all_slots(opp):
            if not ctx.opp_blocked(t):
                remove_energy(ctx, t, 1 - ctx.pid, None, special=True)
        return True
    m = re.fullmatch(r"discard up to (\d+) pokémon tools from your opponent's pokémon", s)
    if m:
        n = int(m.group(1))
        for t in H.all_slots(opp):
            if n <= 0:
                break
            if t.attached_tool and not ctx.opp_blocked(t) and not ctx.dry:
                opp.discard.append(t.attached_tool)
                t.attached_tool = None
                n -= 1
        return True
    if s == "before doing damage, discard all pokémon tools from this pokémon":
        ctx.did = a.attached_tool is not None
        if a.attached_tool and not ctx.dry:
            p.discard.append(a.attached_tool)
            a.attached_tool = None
        return True
    if s in ("discard a stadium in play", "you may discard a stadium in play", "then, discard that stadium", "if your opponent has a stadium in play, discard it",
             "discard that stadium"):
        if g.stadium and not ctx.dry:
            if s.startswith("you may") and g.stadium["owner_pid"] == ctx.pid and not ctx.yes_no("🏟️ 스타디움을 트래쉬할까요?"):
                return True
            g.discard_stadium()
            ctx.note("스타디움 트래쉬")
        return True
    m = re.fullmatch(r"if you do, your opponent can't play any stadium cards from their hand during their next turn", s)
    if m:
        if ctx.did is not False and not ctx.dry:
            H.add_player_effect(g, 1 - ctx.pid, "stadium_lock", g.turn_number + 1, g.turn_number + 1)
        return True

    # ---------------------------------------------------------- hand discard (self)
    m = re.fullmatch(r"discard (a|\d+) (basic (?:" + T_RE + r" )?energy cards?|cards?) from your hand", s)
    if m:
        n = _n(m.group(1))
        et = type_cap(m.group(3))
        pred = (lambda cd: H.basic_energy_of(cd, et)) if "energy" in m.group(2) else (lambda cd: True)
        avail = [c for c in p.hand if pred(CARDS[c["card_id"]])]
        if len(avail) < n:
            ctx.did = False
            ctx.nothing = True
            ctx.stop = True
            return True
        ctx.did = True
        if not ctx.dry:
            disc = avail[:n]
            uids = {c["uid"] for c in disc}
            p.hand = [c for c in p.hand if c["uid"] not in uids]
            p.discard.extend(disc)
        return True
    m = re.fullmatch(r"(you may )?discard up to (\d+) (basic (?:" + T_RE + r" )?)?energy cards from your hand", s)
    if m:
        et = type_cap(m.group(4))
        pred = (lambda cd: H.basic_energy_of(cd, et)) if m.group(3) else (lambda cd: cd["category"] == "energy")
        avail = [c for c in p.hand if pred(CARDS[c["card_id"]])]
        mx = min(int(m.group(2)), len(avail))
        n = ctx.pick_count("⚡ 패에서 트래쉬할 에너지 수", mx, mx)
        ctx.discarded = n
        ctx.did = n > 0
        if not ctx.dry and n:
            disc = avail[:n]
            uids = {c["uid"] for c in disc}
            p.hand = [c for c in p.hand if c["uid"] not in uids]
            p.discard.extend(disc)
        return True
    if s in ("you may discard any number of cards from your hand", "you may discard your hand"):
        if not p.hand:
            ctx.did = False
            return True
        if s == "you may discard your hand":
            ok = ctx.yes_no("🃏 패를 모두 트래쉬할까요?", ai_default=len(p.hand) <= 3)
            ctx.did = ok
            if ok and not ctx.dry:
                ctx.discarded = len(p.hand)
                p.discard.extend(p.hand)
                p.hand = []
            return True
        n = ctx.pick_count("🃏 패에서 트래쉬할 카드 수", len(p.hand), 0)
        ctx.discarded = n
        ctx.did = n > 0
        if not ctx.dry and n:
            disc = p.hand[-n:]
            p.hand = p.hand[:-n]
            p.discard.extend(disc)
        return True
    m = re.fullmatch(r"discard your hand and draw (\d+) cards", s)
    if m:
        if not ctx.dry:
            p.discard.extend(p.hand)
            p.hand = []
            g._draw_cards(ctx.pid, int(m.group(1)))
        return True
    m = re.fullmatch(r"(?:you may )?discard any amount of (basic |" + T_RE + r" )?energy from (?:among )?your pokémon(.*)", s)
    if m or s.startswith("you may discard up to") and "energy from your benched pokémon" in s:
        if m:
            kind = (m.group(1) or "").strip()
            limit = None
            bench_only = False
        else:
            mm = re.fullmatch(r"you may discard up to (\d+) (basic )?energy from your benched pokémon", s)
            if not mm:
                return False
            kind = "basic" if mm.group(2) else ""
            limit = int(mm.group(1))
            bench_only = True
        pool = []
        for sl in (list(p.bench) if bench_only else list(p.bench) + [a]):
            for e in sl.attached_energies:
                cd = CARDS[e["card_id"]]
                if kind == "basic" and not H.is_basic_energy(cd):
                    continue
                if kind and kind != "basic" and type_cap(kind) not in g.effective_energy_provides(sl, e):
                    continue
                pool.append((sl, e))
        mx = len(pool) if limit is None else min(limit, len(pool))
        n = ctx.pick_count("⚡ 내 포켓몬들에게서 트래쉬할 에너지 수", mx, mx)
        ctx.discarded = n
        ctx.did = n > 0
        if not ctx.dry:
            for sl, e in pool[:n]:
                sl.attached_energies = [x for x in sl.attached_energies if x["uid"] != e["uid"]]
                p.discard.append(e)
        if m and m.group(3) and m.group(3).strip():
            rest = m.group(3).strip().lstrip(",").strip()
            if rest.startswith("and "):
                handle_effect(ctx, rest[4:])
        return True
    m = re.fullmatch(r"discard up to (\d+) (" + T_RE + r" )?energy cards from your pokémon", s)
    if m:
        et = type_cap(m.group(3))
        pool = [(sl, e) for sl in H.all_slots(p) for e in sl.attached_energies if not et or et in g.effective_energy_provides(sl, e)]
        mx = min(int(m.group(1)), len(pool))
        n = ctx.pick_count("⚡ 트래쉬할 에너지 수", mx, mx)
        ctx.discarded = n
        if not ctx.dry:
            for sl, e in pool[:n]:
                sl.attached_energies = [x for x in sl.attached_energies if x["uid"] != e["uid"]]
                p.discard.append(e)
        return True

    # ---------------------------------------------------------- deck mill / top cards
    m = re.fullmatch(r"(for each heads, )?discard the top (card|\d+ cards) of (your|your opponent's|each player's) deck", s)
    if m:
        n = 1 if m.group(2) == "card" else int(m.group(2).split()[0])
        if m.group(1):
            n *= ctx.heads
        who = m.group(3)
        pls = [p] if who == "your" else [opp] if who == "your opponent's" else [p, opp]
        if not ctx.dry:
            for pl in pls:
                milled = pl.deck[:n]
                pl.deck = pl.deck[n:]
                pl.discard.extend(milled)
                if pl is p:
                    ctx.found_cards = milled
                else:
                    from engine.ability_ext import check_startling_drop
                    check_startling_drop(ctx.game, 1 - ctx.pid, milled)
            ctx.note(f"덱 위 {n}장 트래쉬")
        return True
    m = re.fullmatch(r"discard the top (\d+) cards of your deck, and this attack does (\d+) damage for each (.+?) (?:that )?you discarded in this way", s)
    if m:
        n = int(m.group(1))
        per = int(m.group(2))
        what = m.group(3)
        milled = p.deck[:n] if not ctx.dry else p.deck[:n]
        pred = filter_from_phrase(what, ctx)
        cnt = sum(1 for c in milled if pred(CARDS[c["card_id"]]))
        ctx.dmg = per * cnt
        if not ctx.dry:
            p.deck = p.deck[n:]
            p.discard.extend(milled)
        ctx.note(f"{per}×{cnt}")
        return True
    m = re.fullmatch(r"discard the top (\d+) cards of your deck and put (\d+) of them into your hand", s)
    if m:
        if not ctx.dry:
            top = p.deck[:int(m.group(1))]
            p.deck = p.deck[int(m.group(1)):]
            keep = top[:int(m.group(2))]
            p.hand.extend(keep)
            p.discard.extend(top[int(m.group(2)):])
        return True
    if s == "look at the top card of your deck":
        return True
    if s == "you may discard that card":
        if not ctx.dry and p.deck and CARDS[p.deck[0]["card_id"]]["category"] == "energy" and len(p.hand) > 3:
            p.discard.append(p.deck.pop(0))
        return True
    m = re.fullmatch(r"look at the top (\d+) cards of (your|your opponent's) deck and put them back in any order", s)
    if m:
        return True
    if s in ("look at the top card of your opponent's deck", "your opponent reveals their hand", "shuffle the other cards back into your deck",
             "your opponent shuffles the other cards back into their deck", "shuffle the revealed cards into your opponent's deck",
             "then, shuffle your deck", "then, shuffle any revealed pokémon back into your deck", "then, shuffle those cards into your deck",
             "then, shuffle those energy cards into your deck") or re.fullmatch(r"look at (\d+) of your opponent's face-down prize cards", s) \
            or re.fullmatch(r"you may turn (\d+) of your face-down prize cards face up", s):
        if not ctx.dry and "shuffle" in s:
            g.rng.shuffle(p.deck if "your opponent" not in s else opp.deck)
        return True
    if s == "you may have your opponent shuffle their deck":
        if not ctx.dry and opp.deck and CARDS[opp.deck[0]["card_id"]]["category"] != "energy":
            g.rng.shuffle(opp.deck)
        return True
    if s == "discard the other cards":
        return True

    # ---------------------------------------------------------- opponent's hand
    m = re.fullmatch(r"your opponent discards (a card|\d+ cards) from their hand", s)
    if m:
        n = 1 if m.group(1) == "a card" else int(m.group(1).split()[0])
        if not ctx.dry:
            for _ in range(min(n, len(opp.hand))):
                c = opp.hand.pop(g.rng.randrange(len(opp.hand))) if opp.is_ai else opp.hand.pop()
                opp.discard.append(c)
        ctx.note(f"상대 패 {n}장 트래쉬")
        return True
    m = re.fullmatch(r"(for each heads, )?discard a random card from your opponent's hand", s)
    if m:
        n = ctx.heads if m.group(1) else 1
        if not ctx.dry:
            for _ in range(min(n, len(opp.hand))):
                opp.discard.append(opp.hand.pop(g.rng.randrange(len(opp.hand))))
        return True
    m = re.fullmatch(r"discard random cards from your opponent's hand until they have (\d+) cards in their hand", s)
    if m:
        if not ctx.dry:
            while len(opp.hand) > int(m.group(1)):
                opp.discard.append(opp.hand.pop(g.rng.randrange(len(opp.hand))))
        return True
    m = re.fullmatch(r"your opponent reveals their hand, and you (discard a card|put an item card|choose a card) you find there(.*)", s)
    if m:
        if not ctx.dry and opp.hand:
            pool = opp.hand
            if "item" in m.group(1):
                pool = [c for c in opp.hand if CARDS[c["card_id"]].get("subtype") == "item"]
            if pool:
                pick = max(pool, key=lambda c: (CARDS[c["card_id"]]["category"] == "trainer", CARDS[c["card_id"]].get("subtype") == "supporter"))
                opp.hand = [c for c in opp.hand if c["uid"] != pick["uid"]]
                if "bottom" in m.group(2):
                    opp.deck.append(pick)
                else:
                    opp.discard.append(pick)
                ctx.note(f"상대 패 [{CARDS[pick['card_id']]['name']}] 제거")
        return True
    if s == "discard a card you find there":
        if not ctx.dry and opp.hand:
            pick = opp.hand.pop(0)
            opp.discard.append(pick)
        return True
    if s == "discard all item cards and pokémon tool cards you find there":
        if not ctx.dry:
            gone = [c for c in opp.hand if CARDS[c["card_id"]].get("subtype") in ("item", "tool")]
            uids = {c["uid"] for c in gone}
            opp.hand = [c for c in opp.hand if c["uid"] not in uids]
            opp.discard.extend(gone)
        return True
    m = re.fullmatch(r"your opponent reveals their hand, and this attack does (\d+) damage for each (energy|trainer) card you find there", s)
    if m:
        cat = m.group(2)
        ctx.dmg = int(m.group(1)) * sum(1 for c in opp.hand if CARDS[c["card_id"]]["category"] == cat)
        return True
    m = re.fullmatch(r"this attack does (\d+) damage for each (trainer|energy) card you find there", s)
    if m:
        ctx.dmg = int(m.group(1)) * sum(1 for c in (ctx.found_cards or opp.hand) if CARDS[c["card_id"]]["category"] == m.group(2))
        return True
    m = re.fullmatch(r"(for each heads, )?choose a random card from your opponent's hand(.*)", s)
    if m:
        n = ctx.heads if m.group(1) else 1
        if not ctx.dry:
            for _ in range(min(n, len(opp.hand))):
                c = opp.hand.pop(g.rng.randrange(len(opp.hand)))
                opp.deck.append(c)
            g.rng.shuffle(opp.deck)
        return True
    if s in ("your opponent reveals those cards and shuffles them into their deck", "your opponent reveals that card and shuffles it into their deck"):
        return True
    m = re.fullmatch(r"your opponent shuffles their hand into their deck and draws (\d+) cards", s)
    if m:
        if not ctx.dry:
            opp.deck.extend(opp.hand)
            opp.hand = []
            g.rng.shuffle(opp.deck)
            g._draw_cards(1 - ctx.pid, int(m.group(1)))
        return True
    m = re.fullmatch(r"each player shuffles their hand into their deck and draws (\d+) cards", s)
    if m:
        if not ctx.dry:
            for pp_id in (ctx.pid, 1 - ctx.pid):
                pl = g.players[pp_id]
                pl.deck.extend(pl.hand)
                pl.hand = []
                g.rng.shuffle(pl.deck)
                g._draw_cards(pp_id, int(m.group(1)))
        return True
    if s in ("shuffle your hand into your deck", "if you do, shuffle your hand into your deck"):
        if not ctx.dry and (s.startswith("shuffle") or ctx.did):
            p.deck.extend(p.hand)
            p.hand = []
            g.rng.shuffle(p.deck)
        return True
    m = re.fullmatch(r"your opponent chooses (\d+) cards from their hand and shuffles those cards into their deck", s)
    if m:
        if not ctx.dry:
            for _ in range(min(int(m.group(1)), len(opp.hand))):
                opp.deck.append(opp.hand.pop(0))
            g.rng.shuffle(opp.deck)
        return True
    if s == "if any of them are heads, your opponent reveals their hand":
        return True
    if s == "for each heads, choose a card you find there and shuffle it into your opponent's deck":
        if not ctx.dry:
            for _ in range(min(ctx.heads, len(opp.hand))):
                opp.deck.append(opp.hand.pop(0))
            g.rng.shuffle(opp.deck)
        return True

    # ---------------------------------------------------------- deck search
    if handle_search(ctx, s):
        return True

    # ---------------------------------------------------------- attach energy
    m = re.fullmatch(r"attach (up to \d+|an?|\d+) (basic )?(?:" + T_RE + r" )?energy cards? from your discard pile to (.+)", s)
    if m:
        qty = m.group(1)
        n = int(qty.split()[-1]) if qty.startswith("up to") else _n(qty)
        et = type_cap(m.group(3))
        tp = m.group(4)
        pred = (lambda cd: H.basic_energy_of(cd, et)) if m.group(2) else (lambda cd: cd["category"] == "energy" and (et is None or cd.get("energy_type") == et))
        if tp.startswith("each of your benched pokémon"):
            n = len(p.bench)
        if ctx.dry:
            return True
        cards = take_from(p.discard, pred, n)
        attach_energies(ctx, cards, tp, "discard")
        return True
    m = re.fullmatch(r"attach (?:an amount of|a number of) basic (?:" + T_RE + r" )?energy(?: cards)? up to the number of heads from your discard pile to (.+)", s)
    if m:
        if not ctx.dry:
            et = type_cap(m.group(1))
            cards = take_from(p.discard, lambda cd: H.basic_energy_of(cd, et), ctx.heads)
            attach_energies(ctx, cards, m.group(2), "discard")
        return True
    m = re.fullmatch(r"choose basic (\w+) energy cards from your discard pile up to the amount of energy attached to all of your opponent's pokémon and attach them to your (\w+) pokémon in any way you like", s)
    if m:
        if not ctx.dry:
            n = sum(H.count_energy(g, x) for x in H.all_slots(opp))
            cards = take_from(p.discard, lambda cd: H.basic_energy_of(cd, type_cap(m.group(1))), n)
            attach_energies(ctx, cards, f"your {m.group(2)} pokémon in any way you like", "discard")
        return True
    m = re.fullmatch(r"(before doing damage, )?(you may )?attach (any number of|up to \d+|an?) (basic )?(?:" + T_RE + r" )?energy cards? from your hand to (.+)", s)
    if m:
        qty = m.group(3)
        et = type_cap(m.group(5))
        tp = m.group(6)
        pred = (lambda cd: H.basic_energy_of(cd, et)) if m.group(4) else (lambda cd: cd["category"] == "energy")
        avail = [c for c in p.hand if pred(CARDS[c["card_id"]])]
        if qty == "any number of":
            n = len(avail)
        elif qty.startswith("up to"):
            n = min(int(qty.split()[-1]), len(avail))
        else:
            n = min(1, len(avail))
        if m.group(2) or qty == "any number of" or qty.startswith("up to"):
            n = ctx.pick_count("⚡ 패에서 붙일 에너지 수", n, n)
        ctx.did = n > 0
        if not ctx.dry and n:
            cards = avail[:n]
            uids = {c["uid"] for c in cards}
            p.hand = [c for c in p.hand if c["uid"] not in uids]
            attach_energies(ctx, cards, tp, "hand")
        return True
    m = re.fullmatch(r"each player may attach up to (\d+) basic energy cards from their hand to their pokémon in any way they like", s)
    if m:
        if not ctx.dry:
            for pl in (opp, p):
                cards = take_from(pl.hand, H.is_basic_energy, int(m.group(1)))
                slots = H.all_slots(pl)
                for i, c in enumerate(cards):
                    if slots:
                        slots[i % len(slots)].attached_energies.append(c)
                    else:
                        pl.hand.append(c)
        return True
    if s == "your opponent does this first":
        return True
    m = re.fullmatch(r"look at the top (\d+) cards of your deck and attach any number of energy cards you find there to your pokémon in any way you like", s)
    if m:
        if not ctx.dry:
            top = p.deck[:int(m.group(1))]
            es = [c for c in top if CARDS[c["card_id"]]["category"] == "energy"]
            uids = {c["uid"] for c in es}
            p.deck = [c for c in p.deck if c["uid"] not in uids]
            attach_energies(ctx, es, "your pokémon in any way you like", "deck")
            g.rng.shuffle(p.deck)
        return True
    m = re.fullmatch(r"attach up to (\d+) energy cards from your opponent's discard pile to their pokémon in any way you like", s)
    if m:
        if not ctx.dry:
            cards = take_from(opp.discard, lambda cd: cd["category"] == "energy", int(m.group(1)))
            slots = opp.bench or H.all_slots(opp)
            for i, c in enumerate(cards):
                slots[i % len(slots)].attached_energies.append(c)
        return True

    # ---------------------------------------------------------- move / return energy
    m = re.fullmatch(r"move (an|a|\d+|all) (basic |" + T_RE + r" )?energy from this pokémon to (.+)", s)
    if m:
        if not p.bench or ctx.dry:
            return True
        kind = (m.group(2) or "").strip()
        pool = [e for e in a.attached_energies if (not kind or (kind == "basic" and H.is_basic_energy(CARDS[e["card_id"]])) or (kind not in ("", "basic") and type_cap(kind) in g.effective_energy_provides(a, e)))]
        n = len(pool) if m.group(2 - 1) == "all" else _n(m.group(1))
        moving = pool[:n]
        uids = {e["uid"] for e in moving}
        a.attached_energies = [e for e in a.attached_energies if e["uid"] not in uids]
        tp = m.group(4)
        if "in any way you like" in tp:
            for i, e in enumerate(moving):
                p.bench[i % len(p.bench)].attached_energies.append(e)
        else:
            t = ctx.pick_own("⚡ 에너지를 옮길 내 벤치 포켓몬 선택", list(p.bench), prefer="energy")
            (t or p.bench[0]).attached_energies.extend(moving)
        return True
    if s in ("move all energy from this pokémon to 1 of your benched pokémon", "move all energy from this pokémon to your benched pokémon in any way you like"):
        if p.bench and not ctx.dry:
            moving = list(a.attached_energies)
            a.attached_energies = []
            t = ctx.pick_own("⚡ 에너지를 옮길 내 벤치 포켓몬 선택", list(p.bench), prefer="energy")
            (t or p.bench[0]).attached_energies.extend(moving)
        return True
    if s.startswith("you may move any amount of") and "energy from your pokémon to your other pokémon" in s:
        return True
    m = re.fullmatch(r"you may move an energy from your opponent's active pokémon to 1 of their benched pokémon", s)
    if m:
        if d and opp.bench and d.attached_energies and not ctx.opp_blocked(d) and not ctx.dry:
            e = d.attached_energies.pop(0)
            opp.bench[0].attached_energies.append(e)
        return True
    if s == "move an energy from 1 of your opponent's pokémon to another of their pokémon":
        if not ctx.dry and d and opp.bench and d.attached_energies and not ctx.opp_blocked(d):
            opp.bench[0].attached_energies.append(d.attached_energies.pop(0))
        return True
    m = re.fullmatch(r"(you may )?put (an|a|\d+|all) (?:" + T_RE + r" )?energy attached to this pokémon into your hand(?: (?:and|to) have this attack do (\d+) more damage)?", s)
    if m:
        if m.group(1) and not ctx.yes_no("⚡ 에너지를 패로 되돌릴까요?"):
            return True
        n = None if m.group(2) == "all" else _n(m.group(2))
        et = type_cap(m.group(3))
        if not ctx.dry:
            pool = [e for e in a.attached_energies if not et or et in g.effective_energy_provides(a, e)]
            back = pool if n is None else pool[:n]
            uids = {e["uid"] for e in back}
            a.attached_energies = [e for e in a.attached_energies if e["uid"] not in uids]
            p.hand.extend(back)
        if m.group(4):
            ctx.dmg += int(m.group(4))
        return True
    m = re.fullmatch(r"you may put (an|\d+) energy attached to your opponent's active (stage (\d) )?pokémon into their hand", s)
    if m:
        if d and (not m.group(2) or d.card_def.get("stage") == f"stage{m.group(3)}") and not ctx.opp_blocked(d) and not ctx.dry:
            for _ in range(_n(m.group(1))):
                if d.attached_energies:
                    opp.hand.append(d.attached_energies.pop(0))
        return True
    m = re.fullmatch(r"(you may )?shuffle (all|\d+) energy attached to this pokémon into your deck(?:,? and (.+)| and have this attack do (\d+) more damage)?", s)
    if m:
        if m.group(1) and not ctx.yes_no("⚡ 에너지를 덱으로 되돌릴까요?"):
            ctx.did = False
            return True
        ctx.did = True
        if not ctx.dry:
            n = None if m.group(2) == "all" else int(m.group(2))
            back = a.attached_energies if n is None else a.attached_energies[:n]
            uids = {e["uid"] for e in back}
            a.attached_energies = [e for e in a.attached_energies if e["uid"] not in uids]
            p.deck.extend(back)
            g.rng.shuffle(p.deck)
        if m.group(4):
            ctx.dmg += int(m.group(4))
        if m.group(3):
            handle_effect(ctx, m.group(3))
        return True
    m = re.fullmatch(r"you may put all energy attached to this pokémon into your hand to have this attack do (\d+) more damage", s)
    if m:
        if ctx.yes_no(f"⚡ 에너지를 모두 패로 되돌리고 {m.group(1)} 추가?"):
            if not ctx.dry:
                p.hand.extend(a.attached_energies)
                a.attached_energies = []
            ctx.dmg += int(m.group(1))
        return True

    # ---------------------------------------------------------- discard-pile recovery
    m = re.fullmatch(r"put (up to \d+|an?|\d+) (.+?) from your discard pile (onto your bench|into your hand)", s)
    if m:
        qty = m.group(1)
        n = int(qty.split()[-1]) if qty.startswith("up to") else _n(qty)
        pred = filter_from_phrase(m.group(2), ctx)
        if m.group(3) == "onto your bench":
            n = min(n, bench_space(ctx))
            pred2 = lambda cd, pr=pred: pr(cd) and cd["category"] == "pokemon" and cd.get("stage") == "basic"
            if not ctx.dry:
                cards = take_from(p.discard, pred2, n)
                put_on_bench(ctx, cards)
                ctx.note(f"트래쉬에서 {len(cards)}마리 벤치로")
        else:
            if not ctx.dry:
                cards = take_from(list(reversed(p.discard)) and p.discard, pred, n)
                p.hand.extend(cards)
        return True
    m = re.fullmatch(r"put a number of cards up to the number of heads from your discard pile into your hand", s)
    if m:
        if not ctx.dry:
            p.hand.extend(take_from(p.discard, lambda cd: True, ctx.heads))
        return True
    m = re.fullmatch(r"shuffle up to (\d+) (.+?) from your discard pile into your deck", s)
    if m:
        if not ctx.dry:
            cards = take_from(p.discard, filter_from_phrase(m.group(2), ctx), int(m.group(1)))
            p.deck.extend(cards)
            g.rng.shuffle(p.deck)
        return True

    # ---------------------------------------------------------- switching
    m = re.fullmatch(r"(you may )?switch this pokémon with 1 of your benched (?:(" + "|".join(TYPE_WORDS) + r") )?pokémon", s)
    if m:
        t = type_cap(m.group(2))
        queue_post_switch_self(ctx, (lambda b: H.is_type(g, b, t)) if t else None, optional=bool(m.group(1)))
        return True
    m = re.fullmatch(r"(?:if you do, )?(you may )?switch out your (?:opponent|oppoennt)'s active pokémon to the bench", s)
    if m:
        if s.startswith("if you do") and not ctx.did:
            return True
        queue_post_opp_switch_out(ctx)
        return True
    m = re.fullmatch(r"(?:if you do, )?switch in (\d+) of your opponent's benched (basic )?pokémon to the active spot", s)
    if m:
        pred = (lambda b: b.card_def.get("stage") == "basic") if m.group(2) else None
        ctx.did = gust_now(ctx, pred)
        return True

    # ---------------------------------------------------------- bounce / remove
    m = re.fullmatch(r"(you may )?(shuffle|put) this pokémon(?: and all attached cards)? into your (deck|hand)", s)
    if m:
        if m.group(1) and not ctx.yes_no("🔁 이 포켓몬을 되돌릴까요?", ai_default=False):
            ctx.did = False
            return True
        ctx.did = True
        if not ctx.dry:
            where = m.group(3)
            ctx.post.append(lambda _f, where=where: g.bounce_slot(ctx.pid, a, where, keep_attached=(where == "deck" or "all attached" in s)))
        return True
    if s == "discard this pokémon and all attached cards":
        if not ctx.dry:
            ctx.post.append(lambda _f: g.bounce_slot(ctx.pid, a, "discard", keep_attached=True))
        return True
    m = re.fullmatch(r"(put|shuffle) (\d+) of your benched pokémon and all attached cards into your (hand|deck)", s)
    if m:
        if p.bench and not ctx.dry:
            t = ctx.pick_own("🔁 되돌릴 내 벤치 포켓몬 선택", list(p.bench), prefer="weak")
            if t:
                g.bounce_slot(ctx.pid, t, m.group(3), keep_attached=True)
        return True
    m = re.fullmatch(r"shuffle (\d+) of your opponent's benched pokémon and all attached cards into their deck", s)
    if m:
        t = ctx.pick_opp("🔁 덱으로 되돌릴 상대 벤치 포켓몬 선택", ctx.opp_slots(bench_only=True))
        if t and not ctx.dry and not ctx.opp_blocked(t):
            g.bounce_slot(1 - ctx.pid, t, "deck", keep_attached=True)
        return True
    if s in ("shuffle that pokémon and all attached cards into their deck",):
        t = getattr(ctx, "last_opp_target", None) or d
        if t and not ctx.dry and t is not opp.active:
            g.bounce_slot(1 - ctx.pid, t, "deck", keep_attached=True)
        return True

    # ---------------------------------------------------------- damage counters
    m = re.fullmatch(r"(?:put|place) (\d+) damage counters? on (.+?)(?: for each (.+))?", s)
    if m:
        amt = 10 * int(m.group(1))
        if m.group(3):
            cnt = count_of(ctx, m.group(3))
            if cnt is None:
                return False
            amt *= cnt
        return do_counters(ctx, amt, m.group(2))
    m = re.fullmatch(r"(?:put|place) damage counters on (your opponent's active pokémon|each of your opponent's benched pokémon) until its remaining hp is (\d+)", s)
    if m:
        rem = int(m.group(2))
        targets = [d] if m.group(1).startswith("your opponent's active") else list(opp.bench)
        for t in targets:
            if t is None:
                continue
            need = t.current_hp(g, 1 - ctx.pid) - rem
            if need > 0:
                ctx.counters(t, need)
        return True
    m = re.fullmatch(r"choose (\d+) of your opponent's pokémon and put (\d+) damage counters on each of them", s)
    if m:
        pool = ctx.opp_slots()
        for _ in range(int(m.group(1))):
            t = ctx.pick_opp(f"🎯 데미지 카운터 {m.group(2)}개를 올릴 상대 포켓몬", pool, value_fn=lambda x: 10 * int(m.group(2)))
            if t is None:
                break
            pool = [x for x in pool if x is not t]
            ctx.counters(t, 10 * int(m.group(2)))
        return True
    m = re.fullmatch(r"put up to (\d+) damage counters on this pokémon", s)
    if m:
        mx = int(m.group(1))
        safe = max(0, (a.current_hp(g, ctx.pid) - 10) // 10)
        n = ctx.pick_count("🩸 이 포켓몬에 올릴 데미지 카운터 수", mx, min(mx, safe))
        ctx.discarded = n
        if not ctx.dry:
            a.damage += 10 * n
        return True
    m = re.fullmatch(r"(double|quadruple) the number of damage counters on each of (your opponent's pokémon|them)", s)
    if m or s.startswith("choose 1 of your opponent's pokémon and quadruple"):
        mult = 4 if "quadruple" in s else 2
        targets = H.all_slots(opp)
        if s.startswith("choose") or (m and m.group(2) == "them"):
            t = ctx.pick_opp("🎯 데미지 카운터를 늘릴 상대 포켓몬", [x for x in targets if x.damage > 0] or targets)
            targets = [t] if t else []
        for t in targets:
            ctx.counters(t, t.damage * (mult - 1))
        return True
    m = re.fullmatch(r"move all damage counters from (\d+) of your benched (?:(.+?) )?pokémon to (your opponent's active pokémon|\d+ of your opponent's pokémon)", s)
    if m:
        pool = [b for b in p.bench if b.damage > 0]
        if m.group(2):
            k = m.group(2)
            pool = [b for b in pool if (k == "ancient" and b.card_def.get("is_ancient")) or (b.card_def.get("owner") or "").lower() + "'s" == k]
        src = ctx.pick_own("🩹 데미지 카운터를 옮길 내 벤치 포켓몬", pool, prefer="damaged")
        if src:
            tgt = d if m.group(3).startswith("your opponent's active") else ctx.pick_opp("🎯 데미지 카운터를 받을 상대 포켓몬", ctx.opp_slots(), value_fn=lambda x: src.damage)
            if tgt and not ctx.dry and not H.player_has_ability(g, ctx.pid, "Watchful Eye") and not H.player_has_ability(g, 1 - ctx.pid, "Watchful Eye"):
                amt = src.damage
                src.damage = 0
                ctx.counters(tgt, amt)
        return True
    if s == "you may move any number of damage counters from your opponent's benched pokémon to their active pokémon":
        if not ctx.dry and d and not ctx.opp_blocked(d):
            for b in opp.bench:
                d.damage += b.damage
                b.damage = 0
        return True
    if s == "you may move any number of damage counters from your opponent's pokémon to their other pokémon in any way you like":
        return True

    # ---------------------------------------------------------- knock outs & prizes
    m = re.fullmatch(r"(?:that pokémon|it|your opponent's active pokémon) is knocked out", s)
    if m:
        if d and not ctx.opp_blocked(d):
            ctx.ko(d)
        return True
    m = re.fullmatch(r"knock out each of your opponent's pokémon that has (\d+) hp or less remaining", s)
    if m:
        for t in H.all_slots(opp):
            if t.current_hp(g, 1 - ctx.pid) <= int(m.group(1)) and not ctx.opp_blocked(t):
                ctx.ko(t)
        return True
    m = re.fullmatch(r"knock out (\d+) of your opponent's pokémon that has exactly (\d+) damage counters on it", s)
    if m:
        pool = [t for t in H.all_slots(opp) if t.damage == 10 * int(m.group(2))]
        t = ctx.pick_opp("💀 기절시킬 상대 포켓몬", pool)
        if t and not ctx.opp_blocked(t):
            ctx.ko(t)
        return True
    m = re.fullmatch(r"knock out (\d+) of your opponent's pokémon", s)
    if m:
        t = ctx.pick_opp("💀 기절시킬 상대 포켓몬", ctx.opp_slots())
        if t and not ctx.opp_blocked(t):
            ctx.ko(t)
        return True
    m = re.fullmatch(r"knock out your opponent's active basic pokémon", s)
    if m:
        if d and d.card_def.get("stage") == "basic" and not ctx.opp_blocked(d):
            ctx.ko(d)
        return True
    m = re.fullmatch(r"knock out (\d+) of your opponent's benched basic pokémon", s)
    if m:
        t = ctx.pick_opp("💀 기절시킬 상대 벤치 기본 포켓몬", ctx.opp_slots(True, lambda x: x.card_def.get("stage") == "basic"))
        if t and not ctx.opp_blocked(t):
            ctx.ko(t)
        return True
    if s == "both active pokémon are knocked out":
        ctx.ko(a)
        ctx.ko(d)
        return True
    if s.startswith("choose a pokémon in play (yours or your opponent's)"):
        return True
    if s.startswith("that has the least hp remaining, except for this pokémon"):
        pool = [x for x in H.all_slots(opp) + H.all_slots(p) if x is not a]
        if pool:
            t = min(pool, key=lambda x: x.current_hp(g, H.owner_pid(g, x)))
            ctx.ko(t)
        return True
    m = re.fullmatch(r"discard (\d+) basic (\w+) energy cards from your hand, and knock out your opponent's active pokémon", s)
    if m:
        avail = [c for c in p.hand if c["card_id"] == f"energy-{m.group(2)}"]
        if len(avail) >= int(m.group(1)):
            if not ctx.dry:
                disc = avail[:int(m.group(1))]
                uids = {c["uid"] for c in disc}
                p.hand = [c for c in p.hand if c["uid"] not in uids]
                p.discard.extend(disc)
            if d and not ctx.opp_blocked(d):
                ctx.ko(d)
        return True
    if s == "if you do, discard your opponent's active pokémon and all attached cards":
        if ctx.did and d and not ctx.dry and not ctx.opp_blocked(d):
            ctx.post.append(lambda _f: g.bounce_slot(1 - ctx.pid, d, "discard", keep_attached=True))
        return True
    m = re.fullmatch(r"take (a|\d+) prize cards?", s)
    if m:
        if not ctx.dry:
            g.take_prizes_direct(ctx.pid, _n(m.group(1)))
        return True
    if s == "discard all energy from this pokémon, and take a prize card":
        remove_energy(ctx, a, ctx.pid, None)
        if not ctx.dry:
            g.take_prizes_direct(ctx.pid, 1)
        return True
    if s.startswith("if you use this attack when you have exactly 1 prize card remaining, you win this game"):
        if g.remaining_prizes_count(ctx.pid) == 1 and not ctx.dry:
            ctx.post.append(lambda _f: g._end_game(ctx.pid, f"{p.name} 님이 기술 효과로 승리했습니다!"))
        return True

    # ---------------------------------------------------------- devolve
    m = re.fullmatch(r"(?:if your opponent's active pokémon is an evolved pokémon, )?devolve (it|each of your opponent's evolved pokémon|1 of your opponent's evolved pokémon) by (putting|shuffling) the highest stage evolution card on it into your opponent's (hand|deck)", s)
    if m:
        to = m.group(3)
        if m.group(1) == "it":
            targets = [d] if d and len(d.stack) >= 2 else []
        elif m.group(1).startswith("each"):
            targets = [x for x in H.all_slots(opp) if len(x.stack) >= 2]
        else:
            t = ctx.pick_opp("⬇️ 퇴화시킬 상대 포켓몬", [x for x in H.all_slots(opp) if len(x.stack) >= 2])
            targets = [t] if t else []
        for t in targets:
            devolve(ctx, t, 1 - ctx.pid, to)
        return True

    # ---------------------------------------------------------- evolution from deck
    if s == "search your deck for a card that evolves from this pokémon and put it onto this pokémon to evolve it":
        evolve_from_deck(ctx, a)
        return True
    if s in ("for each of your benched pokémon, search your deck for a card that evolves from that pokémon and put it onto that pokémon to evolve it",
             "for each of those pokémon, search your deck for a card that evolves from that pokémon and put it onto that pokémon to evolve it",
             "search your deck for a card that evolves from 1 of your pokémon and put it onto that pokémon to evolve it"):
        pool = getattr(ctx, "chosen_evolvers", None) or (list(p.bench) if "benched" in s else H.all_slots(p))
        for sl in pool:
            if evolve_from_deck(ctx, sl) and s.startswith("search your deck for a card that evolves from 1"):
                break
        return True
    m = re.fullmatch(r"choose up to (\d+) of your (\w+) pokémon", s)
    if m:
        ctx.chosen_evolvers = [x for x in H.all_slots(p) if H.is_type(g, x, type_cap(m.group(2)))][:int(m.group(1))]
        return True

    # ---------------------------------------------------------- copy attacks
    m = re.fullmatch(r"choose 1 of your opponent's active (tera )?pokémon's attacks and use it as this attack", s)
    if m:
        if d and (not m.group(1) or d.card_def.get("is_tera")):
            copy_attack(ctx, [(d.card_def["name"], x) for x in (d.card_def.get("attacks") or [])], "📋 사용할 상대 배틀 포켓몬의 기술 선택")
        return True
    if s == "choose 1 of your benched n's pokémon's attacks and use it as this attack":
        atks = [(b.card_def["name"], x) for b in p.bench if b.card_def.get("owner") == "N" for x in (b.card_def.get("attacks") or [])]
        copy_attack(ctx, atks, "📋 사용할 벤치의 N의 포켓몬 기술 선택")
        return True
    if s == "choose an attack from 1 of your opponent's pokémon in play and use it as this attack":
        atks = [(x.card_def["name"], at) for x in H.all_slots(opp) for at in (x.card_def.get("attacks") or [])]
        copy_attack(ctx, atks, "📋 사용할 상대 포켓몬의 기술 선택")
        return True
    if s.startswith("discard the top card of your deck, and if that card is a pokémon that doesn't have a rule box, choose 1 of its attacks"):
        if p.deck:
            top = p.deck[0]
            cd = CARDS[top["card_id"]]
            if not ctx.dry:
                p.discard.append(p.deck.pop(0))
            if cd["category"] == "pokemon" and not H.is_rulebox(cd):
                copy_attack(ctx, [(cd["name"], x) for x in (cd.get("attacks") or [])], "📋 사용할 기술 선택")
        return True
    if s.startswith("discard the top card of your deck, and if that card is a supporter card, use the effect of that card"):
        if p.deck and not ctx.dry:
            top = p.deck.pop(0)
            p.discard.append(top)
            if CARDS[top["card_id"]].get("subtype") == "supporter":
                g.use_supporter_effect_from_attack(ctx.pid, top)
        return True
    m = re.fullmatch(r"reveal the top (\d+) cards of your opponent's deck", s)
    if m:
        ctx.found_cards = opp.deck[:int(m.group(1))]
        return True
    if s == "you may choose an attack from a pokémon you find there and use it as this attack":
        atks = [(CARDS[c["card_id"]]["name"], x) for c in ctx.found_cards if CARDS[c["card_id"]]["category"] == "pokemon" for x in (CARDS[c["card_id"]].get("attacks") or [])]
        copy_attack(ctx, atks, "📋 공개한 카드 중 사용할 기술 선택")
        return True
    m = re.fullmatch(r"(?:you may choose any number of|put up to (\d+)) basic pokémon you find there (?:and put those pokémon )?onto (?:their|your opponent's) bench", s)
    if m:
        if not ctx.dry:
            lim = int(m.group(1)) if m.group(1) else 99
            picked = [c for c in ctx.found_cards if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic"][:lim]
            for c in picked:
                if len(opp.bench) < g.max_bench_size(1 - ctx.pid):
                    opp.deck = [x for x in opp.deck if x["uid"] != c["uid"]]
                    opp.bench.append(g.new_slot(c))
            g.rng.shuffle(opp.deck)
        return True
    m = re.fullmatch(r"reveal the top (\d+) cards of your deck", s)
    if m:
        ctx.found_cards = p.deck[:int(m.group(1))]
        return True
    m = re.fullmatch(r"this attack does (\d+) damage for each future card you find there", s)
    if m:
        ctx.dmg = int(m.group(1)) * sum(1 for c in ctx.found_cards if CARDS[c["card_id"]].get("is_future"))
        return True
    if s == "discard those future cards and shuffle the other cards back into your deck":
        if not ctx.dry:
            fut = [c for c in ctx.found_cards if CARDS[c["card_id"]].get("is_future")]
            uids = {c["uid"] for c in fut}
            p.deck = [c for c in p.deck if c["uid"] not in uids]
            p.discard.extend(fut)
            g.rng.shuffle(p.deck)
        return True
    if s == "you may use the effect of a supporter card you find there as the effect of this attack":
        sup = next((c for c in ctx.found_cards if CARDS[c["card_id"]].get("subtype") == "supporter"), None)
        if sup and not ctx.dry:
            g.use_supporter_effect_from_attack(ctx.pid, sup, from_deck=True)
        return True
    m = re.fullmatch(r"reveal the bottom (\d+) cards of your deck, and this attack does (\d+) damage for each pokémon you find there that has the (.+?) attack", s)
    if m:
        bottom = p.deck[-int(m.group(1)):]
        ctx.dmg = int(m.group(2)) * sum(1 for c in bottom if any(x.get("en_name", "").lower() == m.group(3) for x in (CARDS[c["card_id"]].get("attacks") or [])))
        return True
    m = re.fullmatch(r"reveal any number of (.+?) from your hand, and this attack does (\d+) damage for each (card you revealed|different type of pokémon you revealed) in this way", s)
    if m:
        if m.group(1) == "pokémon":
            types = {CARDS[c["card_id"]].get("type") for c in p.hand if CARDS[c["card_id"]]["category"] == "pokemon"}
            ctx.dmg = int(m.group(2)) * len(types)
        else:
            names = {x.strip() for x in re.split(r",|and", m.group(1)) if x.strip()}
            ctx.dmg = int(m.group(2)) * sum(1 for c in p.hand if CARDS[c["card_id"]]["en_name"].lower() in names)
        return True
    m = re.fullmatch(r"look at the top (\d+) cards of your deck(?:, and you may (reveal any number of pokémon you find there and put them into your hand|put any number of pokémon you find there onto your bench))?", s)
    if m:
        ctx.found_cards = p.deck[:int(m.group(1))]
        if m.group(2):
            handle_effect(ctx, "you may " + m.group(2).replace("reveal any number of pokémon you find there and put them into your hand", "put any number of pokémon you find there into your hand"))
        return True
    m = re.fullmatch(r"you may put any number of pokémon you find there (onto your bench|into your hand)", s)
    if m:
        if not ctx.dry:
            pool = [c for c in ctx.found_cards if CARDS[c["card_id"]]["category"] == "pokemon"]
            if m.group(1) == "onto your bench":
                pool = [c for c in pool if CARDS[c["card_id"]].get("stage") == "basic"][:bench_space(ctx)]
            uids = {c["uid"] for c in pool}
            p.deck = [c for c in p.deck if c["uid"] not in uids]
            if m.group(1) == "onto your bench":
                put_on_bench(ctx, pool)
            else:
                p.hand.extend(pool)
            g.rng.shuffle(p.deck)
        return True

    # ---------------------------------------------------------- multi-hit choices
    m = re.fullmatch(r"choose (\d+) of your opponent's pokémon (\d+) times", s)
    if m:
        ctx.multi_hits = int(m.group(2))
        return True
    m = re.fullmatch(r"for each time you chose a pokémon, do (\d+) damage to it", s)
    if m:
        hits = getattr(ctx, "multi_hits", 1)
        for _ in range(hits):
            t = ctx.pick_opp(f"🎯 {m.group(1)} 데미지를 줄 상대 포켓몬", ctx.opp_slots(), value_fn=lambda x: int(m.group(1)))
            if t is opp.active:
                ctx.dmg += int(m.group(1))
            elif t:
                ctx.damage_other(t, int(m.group(1)))
        return True
    m = re.fullmatch(r"choose (\d+) of your opponent's pokémon and flip a coin for each of your pokémon in play that has \"(.+?)\" in its name", s)
    if m:
        ctx.chosen_target = ctx.pick_opp("🎯 공격할 상대 포켓몬", ctx.opp_slots())
        n = sum(1 for x in H.all_slots(p) if m.group(2) in x.card_def["en_name"].lower())
        ctx.heads = ctx.flips(n)
        ctx.tails = n - ctx.heads
        return True
    m = re.fullmatch(r"this attack does (\d+) damage to the chosen pokémon for each heads", s)
    if m:
        t = getattr(ctx, "chosen_target", None) or d
        amt = int(m.group(1)) * ctx.heads
        if t is opp.active:
            ctx.dmg = amt
        else:
            ctx.dmg = 0
            ctx.damage_other(t, amt)
        return True
    m = re.fullmatch(r"(?:if heads, )?choose (\d+) of your opponent's (benched )?pokémon", s)
    if m:
        pool = ctx.opp_slots(bench_only=bool(m.group(2)))
        ctx.last_opp_target = ctx.pick_opp("🎯 상대 포켓몬 선택", pool)
        return True
    m = re.fullmatch(r"shuffle all of your opponent's benched pokémon that you didn't choose, and all cards attached to those pokémon, into their deck", s)
    if m:
        return True

    if s == "discard a team rocket's energy from this pokémon":
        tre = [e for e in a.attached_energies if CARDS[e["card_id"]]["en_name"] == "Team Rocket's Energy"][:1]
        ctx.discard_from_slot(a, tre, ctx.pid)
        return True
    if s == "for each tails, discard an energy from this pokémon":
        remove_energy(ctx, a, ctx.pid, ctx.tails)
        return True
    m = re.fullmatch(r"(?:if heads, )?choose up to (\d+) of your opponent's benched pokémon", s)
    if m:
        pool = ctx.opp_slots(bench_only=True)
        picked = []
        for _ in range(int(m.group(1))):
            t = ctx.pick_opp("🎯 상대 벤치 포켓몬 선택", [x for x in pool if x not in picked])
            if t is None:
                break
            picked.append(t)
        ctx.chosen_opp = picked
        return True
    if s in ("shuffle those pokémon and all attached cards into your opponent's deck",
             "your opponent shuffles that pokémon and all attached cards into their deck",
             "shuffle that pokémon and all attached cards into your opponent's deck"):
        targets = getattr(ctx, "chosen_opp", None) or ([ctx.last_opp_target] if getattr(ctx, "last_opp_target", None) else [])
        if not ctx.dry:
            for t in targets:
                if t is not None and not ctx.opp_blocked(t):
                    g.bounce_slot(1 - ctx.pid, t, "deck", keep_attached=True)
        return True
    m = re.fullmatch(r"you may discard any number of (.+?) from your hand", s)
    if m:
        pred = filter_from_phrase(m.group(1).replace('that have "team rocket" in their name', "team rocket"), ctx)
        if "team rocket" in m.group(1):
            pred = lambda cd: cd["category"] == "trainer" and cd.get("subtype") == "supporter" and "Team Rocket" in cd["en_name"]
        avail = [c for c in p.hand if pred(CARDS[c["card_id"]])]
        n = ctx.pick_count("🃏 패에서 트래쉬할 카드 수", len(avail), len(avail))
        ctx.discarded = n
        ctx.did = n > 0
        if not ctx.dry and n:
            disc = avail[:n]
            uids = {c["uid"] for c in disc}
            p.hand = [c for c in p.hand if c["uid"] not in uids]
            p.discard.extend(disc)
        return True
    if s == "search your deck for a pokémon and switch it with this pokémon":
        if not ctx.dry:
            pool = [c for c in p.deck if CARDS[c["card_id"]]["category"] == "pokemon"]
            if pool:
                opts = [{"value": c["uid"], "label": CARDS[c["card_id"]]["name"]} for c in pool]
                best = max(pool, key=lambda c: (CARDS[c["card_id"]].get("hp") or 0))
                v = ctx.choose("option", "🔄 이 포켓몬과 바꿀 덱의 포켓몬 선택", opts, best["uid"])
                new = next((c for c in pool if c["uid"] == v), best)
                old_top = a.stack[-1]
                p.deck = [c for c in p.deck if c["uid"] != new["uid"]]
                a.stack[-1] = dict(new)
                a.uid, a.card_id = new["uid"], new["card_id"]
                p.deck.append(old_top)
                g.rng.shuffle(p.deck)
                ctx.note(f"[{CARDS[new['card_id']]['name']}](으)로 변신!")
        elif ctx.dry:
            ctx.key()
        return True
    if s == "if you switched a pokémon in this way, put this card into your deck":
        return True

    # ---------------------------------------------------------- misc
    if s.startswith("if you go first, you can use this attack during your first turn") or s.startswith("you can use this attack only if") \
            or s.startswith("if you go second, you can't use this attack") or "this attack can be used for" in s \
            or s.startswith("if this pokémon is affected by a special condition, ignore all energy") or "this attack can't be used" in s:
        return True
    m = re.fullmatch(r"heal (\d+) damage and remove a special condition from your active pokémon", s)
    if m:
        if not ctx.dry and p.active:
            H.heal_slot(g, ctx.pid, p.active, int(m.group(1)))
            p.active.clear_statuses()
        return True
    return False


def handle_search(ctx: AtkCtx, s: str) -> bool:
    g, p = ctx.game, ctx.p
    m = re.fullmatch(r"(?:if (?:heads|both of them are heads), )?(you may )?search your deck for (up to \d+|any number of|an?|\d+|a number of cards up to the number of heads|an amount of basic (?:\w+ )?energy up to the number of heads) ?(.*)", s)
    if not m:
        m2 = re.fullmatch(r"for each (heads|of your benched pokémon), search your deck for (up to \d+|an?) (.+)", s)
        if not m2:
            return False
        reps = ctx.heads if m2.group(1) == "heads" else len(p.bench)
        if m2.group(1) != "heads":
            # "for each of your benched pokémon, search your deck for a basic X energy card and attach it to that pokémon"
            mm = re.fullmatch(r"basic (\w+) energy card and attach it to that pokémon", m2.group(3))
            if mm and not ctx.dry:
                for b in list(p.bench):
                    cs = take_from(p.deck, lambda cd: H.basic_energy_of(cd, type_cap(mm.group(1))), 1)
                    b.attached_energies.extend(cs)
                g.rng.shuffle(p.deck)
            return True
        for _ in range(reps):
            handle_search(ctx, f"search your deck for {m2.group(2)} {m2.group(3)}")
        return True
    if s.startswith("if heads") and not ctx.last_flip:
        return True
    if s.startswith("if both of them are heads") and ctx.tails:
        return True
    optional, qty, rest = m.group(1), m.group(2), m.group(3).strip()
    if qty.startswith("a number of cards up to the number of heads"):
        n = ctx.heads
        rest = rest or "cards and put them into your hand"
        pred = lambda cd: True
        dest = "hand"
    else:
        if qty.startswith("up to"):
            n = int(qty.split()[-1])
        elif qty == "any number of":
            n = 60
        elif qty.startswith("an amount of basic"):
            n = ctx.heads
            et = re.search(r"basic (\w+) energy", qty)
            rest = f"basic {et.group(1) if et else ''} energy and attach it to this pokémon".replace("  ", " ")
        else:
            n = _n(qty)
        if rest.startswith("cards and put them into your hand") or rest.startswith("card and put it into your hand") or rest in ("cards", "card"):
            pred = lambda cd: True
            dest = "hand"
        else:
            mm = re.fullmatch(r"(.+?)(?:,? reveal (?:it|them),? and put (?:it|them) into your hand| and put (?:it|them) into your hand| and put (?:it|them) onto your bench| and attach (?:it|them) to (.+))", rest)
            if not mm:
                mm2 = re.fullmatch(r"(\d+) cards, shuffle your deck, then put those cards on top of it in any order", rest)
                if mm2 or rest.startswith("cards, shuffle your deck, then put those cards on top"):
                    if not ctx.dry:
                        g.queue_put_on_top(ctx.pid, n)
                    return True
                return False
            what = mm.group(1)
            if "onto your bench" in rest:
                dest = "bench"
            elif mm.group(2):
                dest = "attach:" + mm.group(2)
            else:
                dest = "hand"
            mdiff = re.fullmatch(r"up to (\d+) basic (\w+) energy cards and up to (\d+) basic (\w+) energy cards", f"up to {n} {what}")
            if mdiff:
                if not ctx.dry:
                    cs = take_from(p.deck, lambda cd: H.basic_energy_of(cd, type_cap(mdiff.group(2))), int(mdiff.group(1)))
                    cs += take_from(p.deck, lambda cd: H.basic_energy_of(cd, type_cap(mdiff.group(4))), int(mdiff.group(3)))
                    attach_energies(ctx, cs, dest.split(":", 1)[1], "deck")
                    g.rng.shuffle(p.deck)
                return True
            if "of different types" in what:
                if not ctx.dry:
                    seen, cs = set(), []
                    for c in list(p.deck):
                        cd = CARDS[c["card_id"]]
                        if H.is_basic_energy(cd) and cd.get("energy_type") not in seen and len(cs) < n:
                            seen.add(cd.get("energy_type"))
                            cs.append(c)
                    uids = {c["uid"] for c in cs}
                    p.deck = [c for c in p.deck if c["uid"] not in uids]
                    if dest == "hand":
                        p.hand.extend(cs)
                    else:
                        attach_energies(ctx, cs, dest.split(":", 1)[1], "deck")
                    g.rng.shuffle(p.deck)
                return True
            pred = filter_from_phrase(what, ctx)
    if optional and ctx.dry:
        return True
    if ctx.dry:
        return True
    if dest == "hand":
        g.queue_deck_search(ctx.pid, pred, n, f"🔎 {ctx.atk.get('name')}: 덱에서 패로 가져올 카드 선택")
    elif dest == "bench":
        n = min(n, bench_space(ctx))
        g.queue_deck_search(ctx.pid, lambda cd, pr=pred: pr(cd) and cd["category"] == "pokemon" and cd.get("stage") == "basic", n,
                            f"🔎 {ctx.atk.get('name')}: 벤치로 내보낼 포켓몬 선택", to_bench=True)
        ctx.did = n > 0
        if ctx.did:
            ctx.found_cards = ["bench"]
    else:
        cs = take_from(p.deck, pred, n)
        attach_energies(ctx, cs, dest.split(":", 1)[1], "deck")
        g.rng.shuffle(p.deck)
        ctx.did = bool(cs)
    return True


def dispatch_compound(ctx: AtkCtx, s: str) -> bool:
    """Tries to split 'A, and B' / 'A and B' into independently handled clauses."""
    for sep in (", and ", "; ", " and then "):
        if sep in s:
            parts = s.split(sep, 1)
            left, right = parts[0], parts[1]
            if right.startswith("this attack") or right.startswith("your opponent") or right.startswith("take") or right.startswith("place") \
                    or right.startswith("knock") or right.startswith("make") or right.startswith("heal") or right.startswith("discard") \
                    or right.startswith("draw") or right.startswith("it is") or right.startswith("put") or right.startswith("shuffle"):
                if right.startswith("make your opponent's active pokémon "):
                    right = "your opponent's active pokémon is now " + right.split("active pokémon ", 1)[1]
                ok1 = handle_effect(ctx, left) or dispatch_compound(ctx, left)
                ok2 = handle_effect(ctx, right) or dispatch_compound(ctx, right)
                return ok1 and ok2
    for verb in (" and place ", " and put ", " and this attack ", " and draw ", " and heal ", " and discard "):
        if verb in s:
            left, right = s.split(verb, 1)
            right = verb.strip()[4:] + " " + right
            snap = len(ctx.unhandled)
            if handle_effect(ctx, left) and handle_effect(ctx, right.strip()):
                return True
            break
    m = re.fullmatch(r"you may have this pokémon also do (\d+) damage to itself and make your opponent's active pokémon (\w+)", s)
    if m:
        if ctx.yes_no(f"반동 {m.group(1)}을 받고 상대를 {STATUS_KO.get(m.group(2), m.group(2))} 상태로 만들까요?"):
            handle_effect(ctx, f"this pokémon also does {m.group(1)} damage to itself")
            ctx.set_status(ctx.opp.active, m.group(2), 1 - ctx.pid)
        return True
    m = re.fullmatch(r"if heads, this attack does (\d+) more damage, and heal (\d+) damage from this pokémon", s)
    if m:
        return True
    m = re.fullmatch(r"(?:your opponent's active pokémon is now )?paralyzed, and discard an energy from that pokémon", s)
    if m:
        ctx.set_status(ctx.opp.active, "paralyzed", 1 - ctx.pid)
        if ctx.defender and not ctx.opp_blocked(ctx.defender):
            remove_energy(ctx, ctx.defender, 1 - ctx.pid, 1)
        return True
    return False


# =============================================================================
# Runner
# =============================================================================
def run_text(ctx: AtkCtx) -> None:
    text = ctx.atk.get("en_text") or ""
    sentences = split_sentences(text)
    base_idx = ctx.sent_idx
    for i, s in enumerate(sentences):
        if ctx.stop:
            break
        ctx.sent_idx = base_idx + i
        ctx.sub_idx = 0
        if s.startswith("if tails, this attack does nothing") and ctx.last_flip is not False:
            continue
        ok = handle_effect(ctx, s) or dispatch_compound(ctx, s)
        if not ok:
            ctx.unhandled.append(s)
    if ctx.nothing:
        ctx.dmg = 0


def execute(game, pid, attacker, defender, atk, choices=None) -> Tuple[int, List[str], dict]:
    ctx = AtkCtx(game, pid, attacker, defender, atk, choices=choices, mode="real")
    run_text(ctx)
    flags = {
        "ignore_weak": ctx.ignore_weak,
        "ignore_res": ctx.ignore_res,
        "ignore_def_effects": ctx.ignore_def_effects,
        "weak_mult": ctx.weak_mult,
        "nothing": ctx.nothing,
        "post": ctx.post,
        "extra_prizes": ctx.extra_prizes,
        "unhandled": ctx.unhandled,
    }
    return max(0, ctx.dmg), ctx.notes, flags


def plan_choices(game, pid, attacker, defender, atk, choices) -> Optional[dict]:
    """Returns the first missing human choice (or None when everything is decided)."""
    ctx = AtkCtx(game, pid, attacker, defender, atk, choices=dict(choices), mode="plan")
    try:
        run_text(ctx)
    except Exception:
        return None
    return ctx.missing[0] if ctx.missing else None


def estimate(game, pid, attacker, defender, atk) -> Tuple[int, bool]:
    """(estimated raw damage, attack-does-nothing) without side effects."""
    ctx = AtkCtx(game, pid, attacker, defender, atk, mode="dry")
    try:
        run_text(ctx)
    except Exception:
        return int(atk.get("damage") or 0), False
    return max(0, ctx.dmg), ctx.nothing


def audit(atk: dict, game=None) -> List[str]:
    """Returns the sentences of an attack text that no handler understands (for coverage checks)."""
    if game is None:
        return []
    p = game.players[0]
    ctx = AtkCtx(game, 0, p.active, game.players[1].active, atk, mode="dry")
    run_text(ctx)
    return ctx.unhandled
