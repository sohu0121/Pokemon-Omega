"""
Authoritative H / I / J Standard Pokémon TCG Engine (Offline-Identical Rules).
Supports:
- Pre-game Coin Flip + First/Second Turn Choice
- Mulligan reveal + bonus draw choice + 6 Individual Selectable Prize Cards
- Stadium Zone (1/turn, passive & activatable Stadiums, Area Zero 8-Bench, Jamming Tower, Gravity Mountain, N's Castle)
- Pokémon Tools (1/Pokémon, ACE SPEC Tools, Sparkling Crystal, Hero's Cape, Maximum Belt, Rescue Board, Air Balloon, Lucky Helmet, Survival Brace, Technical Machines)
- Special Energies (Neo Upper, Luminous, Jet, Legacy, Enriching, Mist, Ignition, Prism, Spiky, Team Rocket's)
- Tera Bench-Damage Immunity, Mega Evolution ex 3-Prize Rule, Pokémon ex 2-Prize Rule, Fossils, Rare Candy
- All 5 Special Conditions: Poisoned, Burned, Asleep, Paralyzed, Confused (180° flip + coin self-hit 30)
- Active & Bench Knock Out checks
"""

import copy
import random
import time
from typing import Dict, List, Optional, Set, Tuple

from engine.cards import CARDS, can_rare_candy_evolve, validate_deck
from engine.effect_interpreter import (
    can_play_supporter_first_turn,
    execute_pokemon_ability,
    execute_trainer_effect,
    resolve_attack_effects,
    trigger_on_bench_ability,
    trigger_on_evolve_ability,
)
from engine import effect_hooks as H

STATUS_NAMES_KO = {
    "poisoned": "독",
    "burned": "화상",
    "asleep": "잠듦",
    "paralyzed": "마비",
    "confused": "혼란",
}


class PokemonSlot:
    def __init__(self, card_inst: dict, entered_turn: int = 0, is_fossil_body: bool = False):
        self.uid: str = card_inst["uid"]
        self.card_id: str = card_inst["card_id"]
        self.stack: List[dict] = [dict(card_inst)]
        self.attached_energies: List[dict] = []
        self.attached_tool: Optional[dict] = None
        self.damage: int = 0
        self.statuses: List[str] = []  # "poisoned", "burned", "asleep", "paralyzed", "confused"
        self.entered_turn: int = entered_turn
        self.ability_used_turn: int = -1
        self.is_fossil_body: bool = is_fossil_body

        # Turn/Combat modifiers
        self.cant_attack_turn: int = -1
        self.blocked_attack_name: Optional[str] = None
        self.blocked_attack_turn: int = -1
        self.damage_reduction_next_turn: int = 0
        self.prevent_basic_noncolorless_next_turn: bool = False

        # Generic timed effects & history (see engine/effect_hooks.py)
        self.effects: List[dict] = []
        self.healed_turn: int = -99
        self.last_attack_turn: int = -99
        self.last_attack_name: Optional[str] = None
        self.torrential_heart_turn: int = -99
        self.moved_to_active_turn: int = -99
        self.damaged_by_attack_turn: int = -99

    @property
    def card_def(self) -> dict:
        c = CARDS[self.card_id]
        if self.is_fossil_body and c["category"] == "trainer":
            # Virtualize Fossil Item card as 60-HP Basic Colorless Pokémon!
            return {
                **c,
                "category": "pokemon",
                "stage": "basic",
                "species": c["en_name"],
                "type": "Colorless",
                "hp": 60,
                "prize_value": 1,
                "is_ex": False,
                "is_mega": False,
                "is_tera": False,
                "weakness": None,
                "resistance": None,
                "retreat_cost": 99,  # Fossils cannot retreat
                "abilities": [],
                "attacks": [],
            }
        return c

    def active_tool_def(self, game: "TCGGame") -> Optional[dict]:
        if not self.attached_tool:
            return None
        if game.active_stadium_en_name() == "Jamming Tower":
            return None
        return CARDS.get(self.attached_tool["card_id"])

    def effective_max_hp(self, game: "TCGGame", owner_pid: int) -> int:
        cdef = self.card_def
        hp = int(cdef.get("hp") or 60)
        tdef = self.active_tool_def(game)
        if tdef:
            ten = tdef["en_name"]
            if ten == "Hero's Cape":
                hp += 100
            elif ten == "Ancient Booster Energy Capsule" and cdef.get("is_ancient"):
                hp += 60
            elif ten == "Cynthia's Power Weight" and cdef.get("owner") == "Cynthia":
                hp += 70
            elif ten == "Sacred Charm":
                hp += 30

        st_en = game.active_stadium_en_name()
        if st_en == "Gravity Mountain" and cdef.get("stage") == "stage2":
            hp -= 30
        elif st_en == "Lively Stadium" and cdef.get("stage") == "basic":
            hp += 30
        if not self.is_fossil_body:
            hp += H.hp_bonus(game, self, owner_pid)
        return max(10, hp)

    def current_hp(self, game: "TCGGame", owner_pid: int) -> int:
        return max(0, self.effective_max_hp(game, owner_pid) - self.damage)

    def effective_retreat_cost(self, game: "TCGGame", owner_pid: int) -> int:
        if self.is_fossil_body:
            return 99
        cdef = self.card_def
        rc = int(cdef.get("retreat_cost") or 0)

        st_en = game.active_stadium_en_name()
        if st_en == "N's Castle" and cdef.get("owner") == "N":
            return 0
        if st_en == "Surfing Beach" and (cdef.get("type") == "Water" or cdef.get("stage") == "basic"):
            rc = max(0, rc - 1)

        tdef = self.active_tool_def(game)
        if tdef:
            ten = tdef["en_name"]
            if ten == "Future Booster Energy Capsule" and cdef.get("is_future"):
                return 0
            if ten == "Air Balloon":
                rc -= 2
            elif ten == "Rescue Board":
                if self.current_hp(game, owner_pid) <= 30:
                    return 0
                rc -= 1

        # Check Gravity Gemstone on either Active Pokemon
        for pl in game.players:
            if pl.active and pl.active.active_tool_def(game) and pl.active.active_tool_def(game)["en_name"] == "Gravity Gemstone":
                rc += 1

        return H.retreat_cost_override(game, self, owner_pid, max(0, rc))

    def is_immune_to_status(self, game: "TCGGame") -> bool:
        tdef = self.active_tool_def(game)
        if tdef and tdef["en_name"] == "Ancient Booster Energy Capsule" and self.card_def.get("is_ancient"):
            return True
        if game.active_stadium_en_name() == "Festival Grounds" and self.attached_energies:
            return True
        if "Bubbly Water Energy" in H.energy_names(self) and H.is_type(game, self, "Water"):
            return True
        if H.has_ability(game, self, "Insulation") or H.has_ability(game, self, "Pure Heart"):
            return True
        return False

    def try_apply_status(self, game: "TCGGame", owner_pid: int, status: str) -> bool:
        if self.is_immune_to_status(game):
            return False
        if status == "asleep" and H.has_ability(game, self, "Insomnia"):
            return False
        if status in ("asleep", "paralyzed", "confused"):
            self.statuses = [s for s in self.statuses if s not in ("asleep", "paralyzed", "confused")]
        if status not in self.statuses:
            self.statuses.append(status)
        return True

    def clear_statuses(self) -> None:
        self.statuses = []

    def clear_combat_effects(self) -> None:
        self.clear_statuses()
        # Effects of attacks end when the Pokémon leaves the Active Spot / evolves
        self.effects = [e for e in self.effects if e.get("persist")]
        self.cant_attack_turn = -1
        self.blocked_attack_name = None
        self.blocked_attack_turn = -1
        self.damage_reduction_next_turn = 0
        self.prevent_basic_noncolorless_next_turn = False

    def evolve(self, evo_card_inst: dict, current_turn: int) -> None:
        self.uid = evo_card_inst["uid"]
        self.card_id = evo_card_inst["card_id"]
        self.is_fossil_body = False
        self.stack.append(dict(evo_card_inst))
        self.entered_turn = current_turn
        self.clear_combat_effects()
        self.ability_used_turn = -1

    def all_cards_for_discard(self) -> List[dict]:
        items = list(self.stack) + list(self.attached_energies)
        if self.attached_tool:
            items.append(self.attached_tool)
        return items

    def get_usable_attacks(self, game: "TCGGame") -> List[dict]:
        atks = list(self.card_def.get("attacks") or [])
        tdef = self.active_tool_def(game)
        if tdef and tdef.get("is_tm"):
            # Technical Machine grants an attack
            atks.append({
                "name": tdef["name"],
                "en_name": tdef["en_name"],
                "cost": ["Colorless", "Colorless"],
                "damage": 0,
                "damage_raw": "",
                "damage_mod": "",
                "text": tdef.get("text", ""),
                "en_text": tdef.get("en_text", ""),
                "is_tm_attack": True,
            })
        seen = {a.get("en_name") for a in atks}
        owner = H.owner_pid(game, self)
        if owner is not None and len(self.stack) >= 2 and any(
                H.has_ability(game, s, "Memory Dive") for s in H.all_slots(game.players[owner])):
            for prev in self.stack[:-1]:
                for a in CARDS[prev["card_id"]].get("attacks") or []:
                    if a.get("en_name") not in seen:
                        seen.add(a.get("en_name"))
                        atks.append(dict(a, memory=True))
        if owner is not None and game.players[owner].active is self and H.has_ability(game, self, "Memory Helix"):
            for b in game.players[owner].bench:
                for a in b.card_def.get("attacks") or []:
                    if a.get("en_name") not in seen:
                        seen.add(a.get("en_name"))
                        atks.append(dict(a, borrowed_from=b.card_def["name"]))
        return atks

    def to_dict(self, game: "TCGGame", owner_pid: int) -> dict:
        cdef = self.card_def
        max_hp = self.effective_max_hp(game, owner_pid)
        cur_hp = max(0, max_hp - self.damage)
        tool_disabled = bool(self.attached_tool and game.active_stadium_en_name() == "Jamming Tower")

        return {
            "uid": self.uid,
            "card_id": self.card_id,
            "name": cdef["name"],
            "en_name": cdef["en_name"],
            "type": cdef["type"],
            "stage": cdef["stage"],
            "species": cdef["en_name"],
            "max_hp": max_hp,
            "base_hp": cdef.get("hp", 60),
            "damage": self.damage,
            "current_hp": cur_hp,
            "is_ex": cdef.get("is_ex", False),
            "is_mega": cdef.get("is_mega", False),
            "is_tera": cdef.get("is_tera", False),
            "is_ancient": cdef.get("is_ancient", False),
            "is_future": cdef.get("is_future", False),
            "is_fossil_body": self.is_fossil_body,
            "owner": cdef.get("owner"),
            "prize_value": cdef.get("prize_value", 1),
            "weakness": cdef.get("weakness"),
            "resistance": cdef.get("resistance"),
            "retreat_cost": self.effective_retreat_cost(game, owner_pid),
            "attached_energies": list(self.attached_energies),
            "attached_tool": dict(self.attached_tool) if self.attached_tool else None,
            "tool_disabled": tool_disabled,
            "statuses": list(self.statuses),
            "entered_turn": self.entered_turn,
            "ability_used": self.ability_used_turn == game.turn_number,
            "cant_attack": self.cant_attack_turn == game.turn_number,
            "blocked_attack": self.blocked_attack_name if self.blocked_attack_turn == game.turn_number else None,
            "stack_count": len(self.stack),
            "usable_attacks": self.get_usable_attacks(game),
            "effects": [e["kind"] for e in H.slot_effects(game, self, "prevent") + H.slot_effects(game, self, "cant_attack")
                        + H.slot_effects(game, self, "cant_retreat") + H.slot_effects(game, self, "take_less")],
        }


class PlayerState:
    def __init__(self, pid: int, name: str, deck_card_ids: List[str], is_ai: bool = False):
        self.pid: int = pid
        self.name: str = name
        self.is_ai: bool = is_ai
        self.deck: List[dict] = [
            {"uid": f"p{pid}-{idx + 1}", "card_id": cid}
            for idx, cid in enumerate(deck_card_ids)
        ]
        self.hand: List[dict] = []
        self.prizes: List[Optional[dict]] = [None] * 6  # 6 fixed physical slots!
        self.discard: List[dict] = []
        self.lost_zone: List[dict] = []
        self.active: Optional[PokemonSlot] = None
        self.bench: List[PokemonSlot] = []
        self.setup_ready: bool = False
        self.mulligans: int = 0
        self.prizes_taken: int = 0
        self.legacy_energy_used: bool = False


class TCGGame:
    def __init__(
        self,
        room_id: str,
        p0_name: str,
        p0_deck: List[str],
        p1_name: str,
        p1_deck: List[str],
        p1_is_ai: bool = False,
        ai_difficulty: str = "normal",
        rng_seed: Optional[int] = None,
    ):
        ok0, err0 = validate_deck(p0_deck)
        if not ok0:
            raise ValueError(f"플레이어 1 덱 오류: {err0}")
        ok1, err1 = validate_deck(p1_deck)
        if not ok1:
            raise ValueError(f"플레이어 2 덱 오류: {err1}")

        self.room_id = room_id
        self.rng = random.Random(rng_seed) if rng_seed is not None else random.Random()
        self.ai_difficulty = ai_difficulty
        self.created_at = time.time()

        self.players: List[PlayerState] = [
            PlayerState(0, p0_name, p0_deck, is_ai=False),
            PlayerState(1, p1_name, p1_deck, is_ai=p1_is_ai),
        ]

        # Phases: "choose_order" -> "setup" -> "main" / "promote" -> "game_over"
        self.phase: str = "choose_order"
        self.coin_winner: int = self.rng.randint(0, 1)
        self.first_player: int = self.coin_winner
        self.active_player: int = self.first_player
        self.turn_number: int = 0
        self.winner: Optional[int] = None
        self.win_reason: str = ""

        # Shared Stadium Zone: {"card": dict, "owner_pid": int, "used_turn": Dict[int, int]}
        self.stadium: Optional[dict] = None

        # Turn-scoped flags
        self.energy_attached: bool = False
        self.supporter_played: bool = False
        self.stadium_played: bool = False
        self.retreated: bool = False
        self.last_ditch_used_turn: int = -1
        self.item_lock_until_turn: Dict[int, int] = {0: -1, 1: -1}
        self.pluspower_bonus: int = 0
        self.ex_damage_boost: int = 0
        self.type_damage_boost: Dict[str, int] = {}
        self.briar_active: bool = False

        # Cross-turn state
        self.ko_suffered_on_turn: Dict[int, int] = {0: -99, 1: -99}
        self.fezandipiti_used_turn: int = -1
        self.player_effects: Dict[int, List[dict]] = {0: [], 1: []}
        self.current_attack: Optional[dict] = None
        self.anthea_active: bool = False
        self.attack_history: Dict[int, Dict[int, str]] = {0: {}, 1: {}}
        self.ko_cards_last_turn: Dict[int, List[str]] = {0: [], 1: []}
        self.prizes_taken_on_turn: Dict[int, Dict[int, int]] = {0: {}, 1: {}}
        self.played_this_turn: Dict[int, List[str]] = {0: [], 1: []}
        self.last_damage_taken: Dict[int, int] = {}
        self.backtrack_used_turn: int = -1

        # Interactive prompt queue
        self.pending_prompts: List[dict] = []
        self.after_prompts_end_turn_pid: Optional[int] = None
        self.after_promote_next_turn: bool = False

        self.logs: List[dict] = []
        self.seq: int = 0
        self.last_event: Optional[dict] = None

        self._initialize_pregame()

    # -------------------------------------------------------------------------
    # Helpers & Dynamic Board Queries
    # -------------------------------------------------------------------------
    def _log(self, text: str, kind: str = "info", event: Optional[dict] = None) -> None:
        self.seq += 1
        entry = {"seq": self.seq, "turn": self.turn_number, "kind": kind, "text": text}
        self.logs.append(entry)
        if len(self.logs) > 150:
            self.logs = self.logs[-150:]
        if event is not None:
            event["seq"] = self.seq
            self.last_event = event

    def _flip_coin(self) -> bool:
        return self.rng.choice([True, False])

    def _draw_cards(self, pid: int, count: int) -> int:
        p = self.players[pid]
        drawn = 0
        for _ in range(count):
            if not p.deck:
                break
            p.hand.append(p.deck.pop(0))
            drawn += 1
        return drawn

    def remaining_prizes_count(self, pid: int) -> int:
        return sum(1 for c in self.players[pid].prizes if c is not None)

    def active_stadium_en_name(self) -> Optional[str]:
        if not self.stadium:
            return None
        return CARDS[self.stadium["card"]["card_id"]]["en_name"]

    def can_evolve_bypass_turn_limit(self, slot: PokemonSlot, evo_def: dict) -> bool:
        """Card effect overrides general rule: Forest of Vitality lets Grass Pokémon evolve into Grass Pokémon on the turn played (after first turn)."""
        return (
            self.active_stadium_en_name() == "Forest of Vitality"
            and self.turn_number > 2
            and slot.card_def.get("type") == "Grass"
            and evo_def.get("type") == "Grass"
        )

    def max_bench_size(self, pid: int) -> int:
        if self.active_stadium_en_name() == "Area Zero Underdepths":
            p = self.players[pid]
            all_own = ([p.active] if p.active else []) + p.bench
            if any(s.card_def.get("is_tera") for s in all_own):
                return 8
        return 5

    def _enforce_bench_limits(self) -> None:
        for pid in (0, 1):
            p = self.players[pid]
            limit = self.max_bench_size(pid)
            while len(p.bench) > limit:
                removed = p.bench.pop()
                p.discard.extend(removed.all_cards_for_discard())
                self._log(
                    f"🏟️ 벤치 제한({limit}마리)으로 인해 {p.name}의 벤치 [{removed.card_def['name']}]이(가) 트래쉬되었습니다.",
                    "status",
                )

    def create_fossil_slot(self, card_inst: dict) -> PokemonSlot:
        return PokemonSlot(card_inst, entered_turn=self.turn_number, is_fossil_body=True)

    def has_mist_energy(self, slot: PokemonSlot) -> bool:
        return any(CARDS[e["card_id"]]["en_name"] == "Mist Energy" for e in slot.attached_energies)

    def has_ability_in_play(self, pid: int, ability_en_name: str) -> bool:
        p = self.players[pid]
        slots = ([p.active] if p.active else []) + list(p.bench)
        for sl in slots:
            for ab in sl.card_def.get("abilities") or []:
                if ab.get("en_name") == ability_en_name:
                    return True
        return False

    def _slot_owner_pid(self, slot: PokemonSlot) -> Optional[int]:
        for pid, p in enumerate(self.players):
            if p.active is slot or slot in p.bench:
                return pid
        return None

    # -------------------------------------------------------------------------
    # Generic helpers used by the effect engines (attack_engine / effect_hooks)
    # -------------------------------------------------------------------------
    def new_slot(self, card_inst: dict) -> PokemonSlot:
        return PokemonSlot(card_inst, entered_turn=self.turn_number)

    def slot_targets(self, pid: int, slots: List[PokemonSlot]) -> List[dict]:
        p = self.players[pid]
        res = []
        for sl in slots:
            key = H.slot_key(p, sl)
            if key is None:
                continue
            res.append({"target": key, "name": sl.card_def["name"], "card_id": sl.card_id,
                        "damage": sl.damage, "max_hp": sl.effective_max_hp(self, pid)})
        return res

    def on_active_changed(self, pid: int, old: Optional[PokemonSlot], new: Optional[PokemonSlot]) -> None:
        """Called whenever a Pokémon moves from the Bench to the Active Spot (switch, retreat, gust)."""
        if new is not None:
            new.moved_to_active_turn = self.turn_number
        try:
            from engine.ability_ext import on_switched_in
            on_switched_in(self, pid, old, new)
        except ImportError:
            pass

    def switch_active_with_bench(self, pid: int, bench_idx: int) -> Optional[PokemonSlot]:
        p = self.players[pid]
        if not (0 <= bench_idx < len(p.bench)):
            return None
        old = p.active
        if old:
            old.clear_combat_effects()
        p.active = p.bench[bench_idx]
        if old:
            p.bench[bench_idx] = old
        else:
            p.bench.pop(bench_idx)
        self.on_active_changed(pid, old, p.active)
        return p.active

    def bounce_slot(self, pid: int, sl: PokemonSlot, where: str, keep_attached: bool = True) -> None:
        """Removes a Pokémon from play: where = hand / deck / discard."""
        p = self.players[pid]
        if where == "hand" and self.active_player != pid and any(
                H.has_ability(self, s, "Mentally Calm") for s in H.all_slots(self.players[1 - pid])):
            self._log("🌊 [평정심] 효과로 포켓몬을 패로 되돌릴 수 없습니다.", "ability")
            return
        if p.active is sl:
            p.active = None
        elif sl in p.bench:
            p.bench.remove(sl)
        else:
            return
        pokemon_cards = list(sl.stack)
        attached = list(sl.attached_energies) + ([sl.attached_tool] if sl.attached_tool else [])
        dest = {"hand": p.hand, "deck": p.deck, "discard": p.discard}[where]
        dest.extend(pokemon_cards)
        if keep_attached:
            dest.extend(attached)
        else:
            p.discard.extend(attached)
        if where == "deck":
            self.rng.shuffle(p.deck)
        self._log(f"🔁 [{sl.card_def['name']}]이(가) {'패' if where == 'hand' else '덱' if where == 'deck' else '트래쉬'}(으)로 이동했습니다.", "action")

    def discard_stadium(self) -> None:
        if not self.stadium:
            return
        self.players[self.stadium["owner_pid"]].discard.append(self.stadium["card"])
        self.stadium = None
        self._enforce_bench_limits()

    def take_prizes_direct(self, pid: int, n: int) -> int:
        p = self.players[pid]
        taken = 0
        for i, c in enumerate(p.prizes):
            if taken >= n:
                break
            if c is not None:
                p.hand.append(c)
                p.prizes[i] = None
                p.prizes_taken += 1
                taken += 1
        if taken:
            d = self.prizes_taken_on_turn[pid]
            d[self.turn_number] = d.get(self.turn_number, 0) + taken
            self._log(f"🎴 {p.name} 님이 효과로 프라이즈 카드 {taken}장을 가져갔습니다.", "ko")
            if self.remaining_prizes_count(pid) == 0:
                self._end_game(pid, f"{p.name} 님이 프라이즈 카드를 모두 가져가 승리했습니다!")
        return taken

    def queue_deck_search(self, pid: int, pred, n: int, title: str, to_bench: bool = False) -> int:
        """Queues n single-card deck searches (each skippable). pred(card_def) -> bool or None for any card."""
        p = self.players[pid]
        if n <= 0 or not p.deck:
            self.rng.shuffle(p.deck)
            return 0
        flt = pred if pred is not None else (lambda cd: True)
        if to_bench:
            n = min(n, self.max_bench_size(pid) - len(p.bench))
            base = flt
            flt = lambda cd, b=base: b(cd) and cd["category"] == "pokemon" and cd.get("stage") == "basic"
        opts = self._dedup_card_options(p.deck, flt)
        if not opts or n <= 0:
            self.rng.shuffle(p.deck)
            return 0
        if p.is_ai:
            # AI resolves immediately: prefer cards it has fewest of in hand
            got = 0
            for _ in range(n):
                pool = [c for c in p.deck if flt(CARDS[c["card_id"]])]
                if not pool:
                    break
                c = pool[0]
                p.deck = [x for x in p.deck if x["uid"] != c["uid"]]
                if to_bench and len(p.bench) < self.max_bench_size(pid):
                    p.bench.append(self.new_slot(c))
                else:
                    p.hand.append(c)
                got += 1
            self.rng.shuffle(p.deck)
            self._log(f"🔎 {p.name} 님이 덱에서 카드 {got}장을 가져왔습니다.", "trainer")
            return got
        eff = "deck_search_to_bench_basic" if to_bench else "deck_search_filtered"
        for i in range(n):
            self.pending_prompts.append({
                "pid": pid,
                "type": "choose_card",
                "effect": eff,
                "title": title + (f" ({i + 1}/{n})" if n > 1 else ""),
                "options": opts,
                "allow_skip": True,
            })
        return n

    def queue_bench_search(self, pid: int, pred, n: int, title: str) -> int:
        return self.queue_deck_search(pid, pred, n, title, to_bench=True)

    def queue_put_on_top(self, pid: int, n: int) -> None:
        p = self.players[pid]
        if not p.deck:
            return
        if p.is_ai:
            self.rng.shuffle(p.deck)
            return
        self.pending_prompts.append({
            "pid": pid,
            "type": "choose_card",
            "effect": "put_on_top_deck",
            "remaining": min(2, n),
            "title": "🔝 덱 위에 놓을 카드 선택",
            "options": self._dedup_card_options(p.deck),
            "allow_skip": False,
        })

    def use_supporter_effect_from_attack(self, pid: int, card_inst: dict, from_deck: bool = False) -> None:
        """Uses a Supporter's effect as an attack effect (the card itself doesn't move)."""
        p = self.players[pid]
        cdef = CARDS[card_inst["card_id"]]
        saved = self.supporter_played
        in_discard_before = sum(1 for c in p.discard if c["uid"] == card_inst["uid"])
        try:
            execute_trainer_effect(self, pid, card_inst, cdef)
        finally:
            self.supporter_played = saved
        # Undo the bookkeeping move of the card itself
        seen = 0
        cleaned = []
        for c in p.discard:
            if c["uid"] == card_inst["uid"]:
                seen += 1
                if seen > in_discard_before:
                    continue
            cleaned.append(c)
        p.discard = cleaned
        self._log(f"📜 기술 효과로 [{cdef['name']}]의 효과를 사용했습니다.", "attack")

    def effective_energy_provides(self, slot: PokemonSlot, e_inst: dict) -> List[str]:
        edef = CARDS[e_inst["card_id"]]
        en_name = edef["en_name"]
        if edef["subtype"] == "basic":
            if e_inst["card_id"] == "energy-grass":
                owner_pid = self._slot_owner_pid(slot)
                if owner_pid is not None and self.has_ability_in_play(owner_pid, "Wild Growth"):
                    return ["Grass", "Grass"]
            return list(edef.get("provides", ["Colorless"]))

        if en_name == "Neo Upper Energy":
            if slot.card_def.get("stage") == "stage2":
                return ["Any", "Any"]
            return ["Colorless"]

        if en_name == "Luminous Energy":
            other_specials = sum(
                1 for x in slot.attached_energies
                if x["uid"] != e_inst["uid"] and CARDS[x["card_id"]]["subtype"] == "special"
            )
            return ["Colorless"] if other_specials > 0 else ["Any"]

        if en_name == "Prism Energy":
            return ["Any"] if slot.card_def.get("stage") == "basic" else ["Colorless"]

        if en_name == "Legacy Energy":
            return ["Any"]

        if en_name == "Ignition Energy":
            return ["Colorless", "Colorless", "Colorless"] if slot.card_def.get("stage") != "basic" else ["Colorless"]

        if en_name == "Team Rocket's Energy":
            if slot.card_def.get("owner") == "Team Rocket":
                return ["Psychic", "Darkness"]
            return ["Colorless"]

        return list(edef.get("provides", ["Colorless"]))

    def effective_attack_cost(self, pid: int, slot: PokemonSlot, atk: dict) -> List[str]:
        cost = list(atk.get("cost") or [])
        cdef = slot.card_def
        tdef = slot.active_tool_def(self)

        # Nighttime Mine (Stadium): Tera Pokémon attacks cost 1 more Colorless
        if self.active_stadium_en_name() == "Nighttime Mine" and cdef.get("is_tera"):
            cost.append("Colorless")

        # Blood Moon (Bloodmoon Ursaluna ex): 1 less Colorless per Prize opponent has taken!
        if atk.get("en_name") == "Blood Moon":
            opp_taken = self.players[1 - pid].prizes_taken
            for _ in range(opp_taken):
                if "Colorless" in cost:
                    cost.remove("Colorless")

        # Counter Gain: if player has more remaining prizes than opponent, -1 Colorless
        if tdef and tdef["en_name"] == "Counter Gain":
            if self.remaining_prizes_count(pid) > self.remaining_prizes_count(1 - pid):
                if "Colorless" in cost:
                    cost.remove("Colorless")

        # Hop's Choice Band: -1 Colorless for Hop's Pokemon
        if tdef and tdef["en_name"] == "Hop's Choice Band" and cdef.get("owner") == "Hop":
            if "Colorless" in cost:
                cost.remove("Colorless")

        # Sparkling Crystal (ACE SPEC): Tera Pokemon attacks cost 1 less Energy of ANY type!
        if tdef and tdef["en_name"] == "Sparkling Crystal" and cdef.get("is_tera") and cost:
            # Remove 1 typed requirement (which isn't satisfied yet) or last requirement!
            pool = []
            for e in slot.attached_energies:
                pool.extend(self.effective_energy_provides(slot, e))
            removed = False
            for req in list(cost):
                if req != "Colorless" and req not in pool:
                    cost.remove(req)
                    removed = True
                    break
            if not removed:
                # Prefer removing a typed cost first, else Colorless
                typed = [r for r in cost if r != "Colorless"]
                if typed:
                    cost.remove(typed[0])
                else:
                    cost.pop()

        return H.adjust_attack_cost(self, pid, slot, atk, cost)

    def can_pay_attack(self, pid: int, slot: PokemonSlot, atk: dict) -> bool:
        cost = self.effective_attack_cost(pid, slot, atk)
        pool: List[str] = []
        for e in slot.attached_energies:
            pool.extend(self.effective_energy_provides(slot, e))

        typed_req = [c for c in cost if c != "Colorless"]
        colorless_req = sum(1 for c in cost if c == "Colorless")

        rem = list(pool)
        for req in typed_req:
            if req in rem:
                rem.remove(req)
            elif "Any" in rem:
                rem.remove("Any")
            else:
                return False

        return len(rem) >= colorless_req

    # -------------------------------------------------------------------------
    # Pre-Game Coin Flip & Setup
    # -------------------------------------------------------------------------
    def _initialize_pregame(self) -> None:
        cw_name = self.players[self.coin_winner].name
        self._log(f"🪙 오프닝 동전 던지기 승리: [{cw_name}]! 선공 또는 후공을 선택합니다.", "system")
        self.pending_prompts.append({
            "pid": self.coin_winner,
            "type": "choose_order",
            "effect": "pregame_order",
            "title": "🪙 동전 던지기에 이겼습니다! 선공 / 후공을 선택하세요",
            "options": [
                {"choice": "first", "label": "⚡ 선공 선택 (먼저 에너지 부착·진화 선점)"},
                {"choice": "second", "label": "🔥 후공 선택 (첫 차례부터 서포터·기술 사용 가능)"},
            ],
        })

    def _begin_opening_hands_and_setup(self) -> None:
        self.phase = "setup"
        for pid in (0, 1):
            p = self.players[pid]
            self.rng.shuffle(p.deck)
            safety = 0
            while safety < 60:
                safety += 1
                p.hand = []
                self._draw_cards(pid, 7)
                if any(CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("stage") == "basic" for c in p.hand):
                    break
                p.mulligans += 1
                p.deck.extend(p.hand)
                p.hand = []
                self.rng.shuffle(p.deck)

        m0, m1 = self.players[0].mulligans, self.players[1].mulligans
        if m0 > 0:
            self._log(f"🔄 {self.players[0].name} 님 멀리건 {m0}회 (기본 포켓몬 없음 → 패 공개 후 재셔플)", "system")
        if m1 > 0:
            self._log(f"🔄 {self.players[1].name} 님 멀리건 {m1}회 (기본 포켓몬 없음 → 패 공개 후 재셔플)", "system")

        self._log("패에서 배틀 포켓몬(1마리)과 벤치 포켓몬을 뒷면으로 배치한 뒤 [준비 완료]를 눌러주세요!", "system")

    # -------------------------------------------------------------------------
    # Action Dispatcher
    # -------------------------------------------------------------------------
    def handle_action(self, pid: int, action: dict) -> Tuple[bool, str]:
        if self.phase == "game_over":
            return False, "이미 종료된 게임입니다."

        atype = action.get("type")
        if atype == "surrender":
            self._end_game(1 - pid, f"{self.players[pid].name} 님이 항복을 선언했습니다.")
            return True, "항복 처리되었습니다."

        if self.pending_prompts:
            top_prompt = self.pending_prompts[0]
            if top_prompt["pid"] != pid:
                return False, "상대방의 선택을 기다리는 중입니다."
            return self._handle_prompt_response(pid, action, top_prompt)

        if self.phase == "setup":
            return self._handle_setup_action(pid, action)

        if self.phase != "main":
            return False, "현재 행동을 수행할 수 없는 단계입니다."

        if pid != self.active_player:
            return False, "상대방의 차례입니다."

        return self._handle_main_action(pid, action)

    def _handle_setup_action(self, pid: int, action: dict) -> Tuple[bool, str]:
        p = self.players[pid]
        atype = action.get("type")

        if p.setup_ready:
            return False, "이미 준비 완료 상태입니다."

        if atype == "setup_active":
            uid = action.get("hand_uid")
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에서 카드를 찾을 수 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            explosive = any(a.get("en_name") == "Explosiveness" for a in (cdef.get("abilities") or []))
            if cdef["category"] != "pokemon" or (cdef.get("stage") != "basic" and not explosive):
                return False, "기본(Basic) 포켓몬만 배틀필드에 배치할 수 있습니다."
            if p.active is not None:
                p.hand.append(p.active.stack[0])
            p.hand = [c for c in p.hand if c["uid"] != uid]
            p.active = PokemonSlot(card_inst, entered_turn=0)
            return True, "배틀 포켓몬 배치"

        if atype == "setup_bench":
            uid = action.get("hand_uid")
            if len(p.bench) >= 5:
                return False, "오프닝 벤치에는 최대 5마리까지 배치할 수 있습니다."
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에서 카드를 찾을 수 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            if cdef["category"] != "pokemon" or cdef.get("stage") != "basic":
                return False, "기본(Basic) 포켓몬만 벤치에 배치할 수 있습니다."
            p.hand = [c for c in p.hand if c["uid"] != uid]
            p.bench.append(PokemonSlot(card_inst, entered_turn=0))
            return True, "벤치 포켓몬 배치"

        if atype == "setup_return_pokemon":
            slot_key = action.get("target")
            if slot_key == "active" and p.active is not None:
                p.hand.append(p.active.stack[0])
                p.active = None
                return True, "패로 되돌림"
            if isinstance(slot_key, str) and slot_key.startswith("bench:"):
                idx = int(slot_key.split(":")[1])
                if 0 <= idx < len(p.bench):
                    slot = p.bench.pop(idx)
                    p.hand.append(slot.stack[0])
                    return True, "패로 되돌림"
            return False, "되돌릴 포켓몬이 없습니다."

        if atype == "setup_ready":
            if p.active is None:
                return False, "배틀 포켓몬을 최소 1마리 배치해야 합니다."
            p.setup_ready = True
            self._log(f"✅ {p.name} 님이 포켓몬 세트를 완료했습니다!", "system")
            if self.players[0].setup_ready and self.players[1].setup_ready:
                self._finalize_setup_and_prizes()
            return True, "준비 완료!"

        return False, "유효하지 않은 준비 명령입니다."

    def _finalize_setup_and_prizes(self) -> None:
        # Deal 6 Prize Cards to slots 0..5
        for pid in (0, 1):
            p = self.players[pid]
            p.prizes = [p.deck.pop(0) if p.deck else None for _ in range(6)]

        # Optional Mulligan bonus draw prompt (just like real offline TCG!)
        m0, m1 = self.players[0].mulligans, self.players[1].mulligans
        if m0 != m1:
            beneficiary = 1 if m0 > m1 else 0
            max_bonus = min(abs(m0 - m1), 6)
            self.pending_prompts.append({
                "pid": beneficiary,
                "type": "choose_mulligan_draw",
                "effect": "mulligan_bonus",
                "max_cards": max_bonus,
                "title": f"🎁 상대 멀리건 보너스: 최대 {max_bonus}장까지 원하는 매수를 추가로 뽑을 수 있습니다",
                "options": [{"count": k, "label": f"{k}장 뽑기" if k > 0 else "뽑지 않기 (0장)"} for k in range(max_bonus + 1)],
            })
            return

        self._start_first_turn()

    def _start_first_turn(self) -> None:
        self._log("⚔️ 배틀 오픈! 양측 포켓몬을 앞면으로 공개하고 대전을 시작합니다!", "system", {"type": "battle_start"})
        self.phase = "main"
        self.turn_number = 0
        self._begin_next_turn(self.first_player)

    def _begin_next_turn(self, next_pid: int) -> None:
        if self.phase == "game_over":
            return
        self.turn_number += 1
        self.active_player = next_pid
        self.energy_attached = False
        self.supporter_played = False
        self.stadium_played = False
        self.retreated = False
        self.pluspower_bonus = 0
        self.ex_damage_boost = 0
        self.type_damage_boost = {}
        self.briar_active = False
        self.anthea_active = False
        self.played_this_turn[next_pid] = []
        H.prune_effects(self)

        p = self.players[next_pid]
        # Clear incoming defensive buffs that lasted until start of this player's turn
        for sl in ([p.active] if p.active else []) + p.bench:
            sl.damage_reduction_next_turn = 0
            sl.prevent_basic_noncolorless_next_turn = False

        if not p.deck:
            self._end_game(1 - next_pid, f"{p.name} 님의 덱에 남은 카드가 없어 드로우할 수 없습니다 (덱 아웃 패배)!")
            return

        drawn = self._draw_cards(next_pid, 1)
        self._log(f"▶️ [턴 {self.turn_number}] {p.name} 님의 차례입니다. (1장 드로우)", "turn", {
            "type": "turn_start",
            "pid": next_pid,
            "turn": self.turn_number,
        })

    # -------------------------------------------------------------------------
    # Main Turn Actions
    # -------------------------------------------------------------------------
    def _get_slot(self, pid: int, target: str) -> Optional[PokemonSlot]:
        p = self.players[pid]
        if target == "active":
            return p.active
        if isinstance(target, str) and target.startswith("bench:"):
            try:
                idx = int(target.split(":")[1])
                if 0 <= idx < len(p.bench):
                    return p.bench[idx]
            except ValueError:
                return None
        return None

    def _list_own_targets(self, pid: int, damaged_only: bool = False) -> List[dict]:
        p = self.players[pid]
        res = []
        if p.active and (not damaged_only or p.active.damage > 0 or p.active.statuses):
            res.append({
                "target": "active",
                "name": p.active.card_def["name"],
                "card_id": p.active.card_id,
                "damage": p.active.damage,
                "max_hp": p.active.effective_max_hp(self, pid),
            })
        for i, b in enumerate(p.bench):
            if not damaged_only or b.damage > 0 or b.statuses:
                res.append({
                    "target": f"bench:{i}",
                    "name": b.card_def["name"],
                    "card_id": b.card_id,
                    "damage": b.damage,
                    "max_hp": b.effective_max_hp(self, pid),
                })
        return res

    def _list_opp_all_targets(self, pid: int) -> List[dict]:
        opp = self.players[1 - pid]
        res = []
        if opp.active:
            res.append({
                "target": "active",
                "name": opp.active.card_def["name"],
                "card_id": opp.active.card_id,
                "damage": opp.active.damage,
                "max_hp": opp.active.effective_max_hp(self, 1 - pid),
            })
        for i, b in enumerate(opp.bench):
            res.append({
                "target": f"bench:{i}",
                "name": b.card_def["name"],
                "card_id": b.card_id,
                "damage": b.damage,
                "max_hp": b.effective_max_hp(self, 1 - pid),
            })
        return res

    def _dedup_card_options(self, card_list: List[dict], filter_fn=None) -> List[dict]:
        counts: Dict[str, int] = {}
        first_inst: Dict[str, dict] = {}
        order: List[str] = []
        for c in card_list:
            cdef = CARDS[c["card_id"]]
            if filter_fn and not filter_fn(cdef):
                continue
            cid = c["card_id"]
            if cid not in counts:
                counts[cid] = 0
                first_inst[cid] = c
                order.append(cid)
            counts[cid] += 1
        return [
            {
                "uid": first_inst[cid]["uid"],
                "card_id": cid,
                "name": CARDS[cid]["name"],
                "count": counts[cid],
            }
            for cid in order
        ]

    def queue_opp_bench_switch_prompt(self, pid: int, title: str, then_switch_self: bool = False) -> None:
        opp = self.players[1 - pid]
        targets = [
            {
                "target": f"bench:{i}",
                "name": b.card_def["name"],
                "card_id": b.card_id,
                "damage": b.damage,
                "max_hp": b.effective_max_hp(self, 1 - pid),
            }
            for i, b in enumerate(opp.bench)
        ]
        self.pending_prompts.append({
            "pid": pid,
            "type": "choose_opp_bench",
            "effect": "prime_catcher_opp" if then_switch_self else "boss_orders",
            "title": title,
            "targets": targets,
        })

    def queue_self_bench_switch_prompt(self, pid: int, title: str) -> None:
        p = self.players[pid]
        targets = [
            {
                "target": f"bench:{i}",
                "name": b.card_def["name"],
                "card_id": b.card_id,
                "damage": b.damage,
                "max_hp": b.effective_max_hp(self, pid),
            }
            for i, b in enumerate(p.bench)
        ]
        self.pending_prompts.append({
            "pid": pid,
            "type": "choose_own_pokemon",
            "effect": "switch_item",
            "title": title,
            "targets": targets,
        })

    def _consume_trainer_card(self, pid: int, card_inst: dict, cdef: dict, to_discard: bool = True) -> None:
        p = self.players[pid]
        p.hand = [c for c in p.hand if c["uid"] != card_inst["uid"]]
        if to_discard:
            p.discard.append(card_inst)
        if cdef.get("subtype") == "supporter":
            self.supporter_played = True

    def _handle_main_action(self, pid: int, action: dict) -> Tuple[bool, str]:
        p = self.players[pid]
        opp = self.players[1 - pid]
        atype = action.get("type")

        if atype == "play_basic_bench":
            uid = action.get("hand_uid")
            max_b = self.max_bench_size(pid)
            if len(p.bench) >= max_b:
                return False, f"벤치가 가득 찼습니다 (최대 {max_b}마리)."
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에 해당 카드가 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            if cdef["category"] != "pokemon" or cdef.get("stage") != "basic":
                from engine.ability_ext import hand_bench_allowed
                ok_hb = hand_bench_allowed(self, pid, cdef) if cdef["category"] == "pokemon" else None
                if ok_hb != "ok":
                    return False, ok_hb or "기본 포켓몬만 바로 벤치에 내보낼 수 있습니다."
                if getattr(self, "hand_bench_turn", {}).get((pid, cdef["en_name"])) == self.turn_number:
                    return False, "이 특성은 한 차례에 1번만 사용할 수 있습니다."
                if not hasattr(self, "hand_bench_turn"):
                    self.hand_bench_turn = {}
                self.hand_bench_turn[(pid, cdef["en_name"])] = self.turn_number
            blk = H.play_blocked_reason(self, pid, cdef)
            if blk:
                return False, blk

            p.hand = [c for c in p.hand if c["uid"] != uid]
            new_slot = PokemonSlot(card_inst, entered_turn=self.turn_number)
            p.bench.append(new_slot)
            if self.active_stadium_en_name() == "Risky Ruins" and cdef.get("type") != "Darkness":
                new_slot.damage += 20
                self._log(f"🏟️ [위험한 폐허] 효과! 벤치에 나온 [{cdef['name']}]에게 데미지 카운터 2개(20)가 올려집니다.", "trainer")
            self._log(f"🐾 {p.name} → 벤치에 [{cdef['name']}] 배치!", "action", {
                "type": "bench_play",
                "pid": pid,
                "card_id": cdef["id"],
            })
            trigger_on_bench_ability(self, pid, new_slot)
            self._check_and_process_kos()
            return True, "벤치 배치 완료"

        if atype == "attach_energy":
            if self.energy_attached:
                return False, "에너지는 한 차례에 1장만 붙일 수 있습니다."
            uid = action.get("hand_uid")
            target = action.get("target", "active")
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에 해당 에너지 카드가 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            if cdef["category"] != "energy":
                return False, "에너지 카드가 아닙니다."
            slot = self._get_slot(pid, target)
            if slot is None:
                return False, "대상 포켓몬이 없습니다."

            if cdef["en_name"] == "Team Rocket's Energy" and slot.card_def.get("owner") != "Team Rocket":
                return False, "로켓단의 에너지는 '로켓단의 포켓몬'에게만 붙일 수 있습니다!"
            if H.slot_effects(self, slot, "no_energy_attach"):
                return False, "상대 기술 효과로 이 포켓몬에게는 패에서 에너지를 붙일 수 없습니다."

            p.hand = [c for c in p.hand if c["uid"] != uid]
            slot.attached_energies.append(card_inst)
            self.energy_attached = True

            # Festival Grounds / Bubbly Water Energy cure status when energy attached
            if self.active_stadium_en_name() == "Festival Grounds" or slot.is_immune_to_status(self):
                slot.clear_statuses()
            if cdef["en_name"] == "Telepathic Psychic Energy" and H.is_type(self, slot, "Psychic"):
                self.queue_bench_search(pid, lambda c: c.get("type") == "Psychic", 2, "🔮 텔레파시 초 에너지: 벤치로 내보낼 기본 초 포켓몬")

            self._log(f"⚡ {p.name} → [{slot.card_def['name']}]에게 [{cdef['name']}] 부착!", "action", {
                "type": "energy_attach",
                "pid": pid,
                "target": target,
            })

            # Special Energy on-attach triggers!
            if cdef["en_name"] == "Jet Energy" and target.startswith("bench:") and p.active:
                b_idx = int(target.split(":")[1])
                old_active = p.active
                old_active.clear_combat_effects()
                p.active = p.bench[b_idx]
                p.bench[b_idx] = old_active
                self.on_active_changed(pid, old_active, p.active)
                self._log(f"✈️ [제트 에너지] 효과로 [{p.active.card_def['name']}]이(가) 배틀필드로 이동했습니다!", "action")
            elif cdef["en_name"] == "Enriching Energy":
                drawn = self._draw_cards(pid, 4)
                self._log(f"💎 ACE SPEC [풍요 에너지] 효과! 카드를 {drawn}장 뽑았습니다!", "action")

            for eff in H.slot_effects(self, slot, "energy_attach_counters"):
                slot.damage += int(eff.get("amount", 0))
                self._log(f"☠️ 상대 기술 효과! [{slot.card_def['name']}]에게 데미지 카운터가 올려졌습니다.", "status")
            try:
                from engine.ability_ext import on_energy_attached
                on_energy_attached(self, pid, slot, card_inst, from_hand=True)
            except ImportError:
                pass
            self._check_and_process_kos()
            if H.slot_effects(self, slot, "energy_attach_ends_turn") and self.phase == "main":
                self._log("⛔ 상대 기술 효과로 차례가 끝납니다!", "status")
                self._finish_turn_or_wait_prompts(pid)
            return True, "에너지 부착 완료"

        if atype == "attach_tool":
            uid = action.get("hand_uid")
            target = action.get("target", "active")
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에 해당 도구 카드가 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            if cdef["category"] != "trainer" or cdef.get("subtype") != "tool":
                return False, "포켓몬의 도구 카드가 아닙니다."
            slot = self._get_slot(pid, target)
            if slot is None:
                return False, "대상 포켓몬이 없습니다."
            if slot.attached_tool is not None:
                return False, f"[{slot.card_def['name']}]에게는 이미 도구가 붙어 있습니다 (포켓몬당 1개)."
            blk = H.play_blocked_reason(self, pid, cdef)
            if blk:
                return False, blk
            if self.item_lock_until_turn.get(pid, -1) >= self.turn_number:
                return False, "상대의 기술 효과로 이번 차례에는 패에서 아이템(도구 포함)을 사용할 수 없습니다!"

            p.hand = [c for c in p.hand if c["uid"] != uid]
            slot.attached_tool = card_inst
            if slot.is_immune_to_status(self):
                slot.clear_statuses()
            self._log(f"🛡️ {p.name} → [{slot.card_def['name']}]에게 도구 [{cdef['name']}] 장착!", "trainer")
            return True, "도구 장착 완료"

        if atype == "play_stadium":
            uid = action.get("hand_uid")
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에 해당 스타디움이 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            from engine import trainer_ext
            blk = trainer_ext.stadium_play_blocked(self, pid, cdef)
            if blk:
                return False, blk
            if self.stadium_played and cdef.get("en_name") != "Ange Floette":
                return False, "스타디움은 자신의 차례에 1장만 내놓을 수 있습니다."
            if cdef["category"] != "trainer" or cdef.get("subtype") != "stadium":
                return False, "스타디움 카드가 아닙니다."
            if self.active_stadium_en_name() == cdef["en_name"]:
                return False, f"이미 같은 이름의 스타디움 [{cdef['name']}]이(가) 필드에 나와 있습니다!"
            blk = H.play_blocked_reason(self, pid, cdef)
            if blk:
                return False, blk

            p.hand = [c for c in p.hand if c["uid"] != uid]
            if self.stadium is not None:
                old_owner = self.stadium["owner_pid"]
                self.players[old_owner].discard.append(self.stadium["card"])
            self.stadium = {"card": card_inst, "owner_pid": pid, "used_turn": {}}
            self.stadium_played = True
            self.played_this_turn[pid].append(cdef["id"])
            self._log(f"🏟️ {p.name} 님이 스타디움 [{cdef['name']}]을(를) 펼쳤습니다!", "trainer")

            self._enforce_bench_limits()
            self._check_and_process_kos()
            return True, "스타디움 발동!"

        if atype == "use_stadium":
            if not self.stadium:
                return False, "필드에 스타디움이 없습니다."
            if self.stadium["used_turn"].get(pid) == self.turn_number:
                return False, "이번 차례에 이미 스타디움 효과를 사용했습니다."
            st_def = CARDS[self.stadium["card"]["card_id"]]
            return self._execute_stadium_active_effect(pid, st_def)

        if atype == "evolve":
            if H.player_effects(self, pid, "evolve_lock"):
                return False, "상대 기술 효과로 이번 차례에는 패에서 진화할 수 없습니다."
            uid = action.get("hand_uid")
            target = action.get("target", "active")
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에 진화 카드가 없습니다."
            evo_def = CARDS[card_inst["card_id"]]
            if evo_def["category"] != "pokemon" or evo_def.get("stage") not in ("stage1", "stage2"):
                return False, "진화 포켓몬 카드가 아닙니다."
            slot = self._get_slot(pid, target)
            if slot is None:
                return False, "대상 포켓몬이 없습니다."
            if any(a.get("en_name") == "Hero's Spirit" for a in (evo_def.get("abilities") or [])):
                return False, "이 포켓몬은 [제로투히어로] 특성으로만 필드에 나올 수 있습니다."
            if not H.evolves_into(self, slot, evo_def):
                return False, f"[{evo_def['name']}]은(는) [{evo_def.get('evolves_from_name')}]에서 진화합니다."
            early = H.evolve_allowed_early(self, pid, slot, evo_def)
            if self.turn_number <= 2 and not early:
                return False, "양 플레이어의 첫 번째 차례에는 포켓몬을 진화시킬 수 없습니다."
            if slot.entered_turn >= self.turn_number and not self.can_evolve_bypass_turn_limit(slot, evo_def) and not early:
                return False, "이번 차례에 내보냈거나 진화한 포켓몬은 바로 진화시킬 수 없습니다."

            old_name = slot.card_def["name"]
            p.hand = [c for c in p.hand if c["uid"] != uid]
            keep_conf = "confused" in slot.statuses and self.active_stadium_en_name() == "Dizzying Valley"
            slot.evolve(card_inst, self.turn_number)
            if keep_conf:
                slot.statuses.append("confused")
            self._log(f"✨ {p.name}의 [{old_name}] → [{evo_def['name']}] 진화!", "evolve", {
                "type": "evolve",
                "pid": pid,
                "target": target,
                "card_id": evo_def["id"],
            })
            trigger_on_evolve_ability(self, pid, slot)
            self._enforce_bench_limits()
            self._check_and_process_kos()
            return True, f"{evo_def['name']} 진화 완료!"

        if atype == "discard_fossil":
            target = action.get("target")
            slot = self._get_slot(pid, target)
            if not slot or not slot.is_fossil_body:
                return False, "트래쉬할 화석 포켓몬이 아닙니다."
            if target == "active" and not p.bench:
                return False, "필드에 남은 유일한 포켓몬은 스스로 트래쉬할 수 없습니다."
            p.discard.extend(slot.all_cards_for_discard())
            if target == "active":
                p.active = p.bench.pop(0)
            else:
                idx = int(target.split(":")[1])
                p.bench.pop(idx)
            self._log(f"🦴 {p.name} 님이 필드의 화석을 트래쉬했습니다.", "action")
            return True, "화석 트래쉬 완료"

        if atype == "use_ability":
            source = action.get("source", "active")
            ab_idx = int(action.get("ability_index", 0))
            slot = self._get_slot(pid, source)
            if slot is None:
                return False, "포켓몬을 찾을 수 없습니다."
            abilities = slot.card_def.get("abilities") or []
            if not (0 <= ab_idx < len(abilities)):
                return False, "특성이 없습니다."
            ab = abilities[ab_idx]
            if slot.ability_used_turn == self.turn_number and "as often as you like" not in ab.get("en_text", "").lower():
                return False, "이 특성은 이번 차례에 이미 사용했습니다."
            ok, msg = execute_pokemon_ability(self, pid, source, slot, ab)
            if ok:
                self._check_and_process_kos()
            return ok, msg

        if atype == "play_trainer":
            uid = action.get("hand_uid")
            card_inst = next((c for c in p.hand if c["uid"] == uid), None)
            if not card_inst:
                return False, "패에 해당 카드가 없습니다."
            cdef = CARDS[card_inst["card_id"]]
            if cdef["category"] != "trainer":
                return False, "트레이너스 카드가 아닙니다."
            if cdef["subtype"] == "tool":
                return self._handle_main_action(pid, {"type": "attach_tool", "hand_uid": uid, "target": action.get("target", "active")})
            if cdef["subtype"] == "stadium":
                return self._handle_main_action(pid, {"type": "play_stadium", "hand_uid": uid})
            if cdef["subtype"] == "item":
                if self.item_lock_until_turn.get(pid, -1) >= self.turn_number:
                    return False, "상대의 기술 효과로 이번 차례에는 패에서 아이템 카드를 사용할 수 없습니다!"
            blk = H.play_blocked_reason(self, pid, cdef)
            if blk:
                return False, blk
            if cdef["subtype"] == "supporter":
                if self.turn_number == 1 and not can_play_supporter_first_turn(cdef):
                    return False, "선공 플레이어의 첫 번째 차례에는 이 서포터를 사용할 수 없습니다 (시유 등은 예외)."
                if self.supporter_played:
                    return False, "서포터는 자신의 차례에 1장만 사용할 수 있습니다."

            if H.player_effects(self, pid, "trainer_flip") and cdef["subtype"] in ("item", "supporter"):
                if not self._flip_coin():
                    self._consume_trainer_card(pid, card_inst, cdef)
                    self._log(f"🪙 동전 뒷면! [{cdef['name']}]은(는) 효과 없이 트래쉬되었습니다.", "trainer")
                    return True, "동전 뒷면 - 트레이너스 실패"
            ok, msg = execute_trainer_effect(self, pid, card_inst, cdef)
            if ok:
                self.played_this_turn[pid].append(cdef["id"])
                self._enforce_bench_limits()
                self._check_and_process_kos()
            return ok, msg

        if atype == "retreat":
            if self.retreated:
                return False, "후퇴는 한 차례에 1번만 할 수 있습니다."
            if p.active is None:
                return False, "배틀 포켓몬이 없습니다."
            if p.active.is_fossil_body:
                return False, "화석 상태에서는 후퇴할 수 없습니다."
            if "asleep" in p.active.statuses or "paralyzed" in p.active.statuses:
                return False, "잠듦 또는 마비 상태인 포켓몬은 후퇴할 수 없습니다 (혼란은 후퇴 가능)."
            if not p.bench:
                return False, "교체할 벤치 포켓몬이 없습니다."
            blk = H.retreat_blocked_reason(self, pid, p.active)
            if blk:
                return False, blk
            bench_idx = int(action.get("bench_index", -1))
            if not (0 <= bench_idx < len(p.bench)):
                return False, "교체할 벤치 포켓몬을 올바르게 선택하세요."

            rcost = p.active.effective_retreat_cost(self, pid)
            chosen_uids = self._select_retreat_energies(p.active, rcost)
            if chosen_uids is None:
                return False, f"후퇴 비용(에너지 {rcost}개)이 부족합니다."
            from engine.ability_ext import retreat_fails
            if retreat_fails(self, pid):
                self.retreated = True
                return True, "후퇴 실패 (미끈미끈 슬라이딩)"

            disc = [e for e in p.active.attached_energies if e["uid"] in chosen_uids]
            p.active.attached_energies = [e for e in p.active.attached_energies if e["uid"] not in chosen_uids]
            p.discard.extend(disc)

            old_active = p.active
            old_active.clear_combat_effects()
            new_active = p.bench[bench_idx]
            p.active = new_active
            p.bench[bench_idx] = old_active
            self.retreated = True
            self.on_active_changed(pid, old_active, new_active)

            self._log(f"🏃 {p.name} → [{old_active.card_def['name']}] 후퇴, [{new_active.card_def['name']}] 출전!", "action", {
                "type": "retreat", "pid": pid
            })
            return True, "후퇴 완료"

        if atype == "attack":
            if p.active is None or opp.active is None:
                return False, "배틀 포켓몬이 없습니다."
            if "asleep" in p.active.statuses or "paralyzed" in p.active.statuses:
                return False, "잠듦 또는 마비 상태에서는 기술을 사용할 수 없습니다."
            if p.active.cant_attack_turn == self.turn_number:
                return False, "지난 기술의 반동 효과로 이번 차례에는 공격할 수 없습니다."

            atk_idx = int(action.get("attack_index", 0))
            attacks = p.active.get_usable_attacks(self)
            if not (0 <= atk_idx < len(attacks)):
                return False, "유효하지 않은 기술입니다."
            atk = attacks[atk_idx]
            if self.turn_number == 1 and not H.can_attack_first_turn(self, pid, p.active, atk):
                return False, "선공 플레이어의 첫 번째 차례에는 기술을 사용할 수 없습니다."
            blk = H.attack_blocked_reason(self, pid, p.active, atk)
            if blk:
                return False, blk

            if p.active.blocked_attack_turn == self.turn_number and p.active.blocked_attack_name == atk.get("en_name"):
                return False, f"이번 차례에는 [{atk['name']}]을(를) 연속 사용할 수 없습니다."

            if not self.can_pay_attack(pid, p.active, atk):
                return False, f"[{atk['name']}]에 필요한 에너지가 부족합니다."

            self._resolve_combat_attack(pid, atk)
            return True, f"{atk['name']}!"

        if atype == "end_turn":
            self._log(f"⏭️ {p.name} 님이 차례를 마쳤습니다.", "turn")
            self._end_of_turn_sequence(pid)
            return True, "턴 종료"

        return False, "알 수 없는 명령입니다."

    def _select_retreat_energies(self, slot: PokemonSlot, rcost: int) -> Optional[List[str]]:
        if rcost <= 0:
            return []
        scored = []
        for e in slot.attached_energies:
            prov = self.effective_energy_provides(slot, e)
            val = len(prov)
            scored.append((val, e["uid"]))
        total = sum(v for v, _ in scored)
        if total < rcost:
            return None
        chosen = []
        paid = 0
        for val, uid in scored:
            if paid >= rcost:
                break
            chosen.append(uid)
            paid += val
        return chosen

    def _execute_stadium_active_effect(self, pid: int, st_def: dict) -> Tuple[bool, str]:
        p = self.players[pid]
        en_name = st_def["en_name"]
        en_text = st_def.get("en_text", "").lower()
        from engine import trainer_ext
        res = trainer_ext.use_stadium(self, pid, en_name)
        if res is not None:
            return res

        if en_name == "Grand Tree":
            # ACE SPEC Stadium: Search deck for Stage 1 to evolve Basic, then Stage 2!
            basics = [(f"bench:{i}" if i >= 0 else "active", sl)
                      for i, sl in ([-1, p.active] if p.active else []) + list(enumerate(p.bench))
                      if sl and sl.card_def.get("stage") == "basic" and sl.entered_turn < self.turn_number]
            if not basics:
                return False, "진화시킬 수 있는 기본 포켓몬이 없습니다."
            self.stadium["used_turn"][pid] = self.turn_number
            tkey, target_sl = basics[0]
            s1 = next((c for c in p.deck if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("evolves_from") == target_sl.card_def["en_name"]), None)
            if s1:
                p.deck = [c for c in p.deck if c["uid"] != s1["uid"]]
                target_sl.evolve(s1, self.turn_number)
                s2 = next((c for c in p.deck if CARDS[c["card_id"]]["category"] == "pokemon" and CARDS[c["card_id"]].get("evolves_from") == target_sl.card_def["en_name"]), None)
                if s2:
                    p.deck = [c for c in p.deck if c["uid"] != s2["uid"]]
                    target_sl.evolve(s2, self.turn_number)
                self.rng.shuffle(p.deck)
                self._log(f"🌳 [위대한 대수] 효과로 [{target_sl.card_def['name']}](으)로 연속 진화했습니다!", "trainer")
                return True, "위대한 대수 발동!"
            return False, "덱에 매칭되는 진화 카드가 없습니다."

        if en_name == "Levincia":
            lights = [c for c in p.discard if c["card_id"] == "energy-lightning"][:2]
            if not lights:
                return False, "트래쉬에 기본 번개 에너지가 없습니다."
            self.stadium["used_turn"][pid] = self.turn_number
            uids = {c["uid"] for c in lights}
            p.discard = [c for c in p.discard if c["uid"] not in uids]
            p.hand.extend(lights)
            self._log(f"🏟️ [볼 진] 효과! 트래쉬에서 기본 번개 에너지 {len(lights)}장을 패로 가져왔습니다.", "trainer")
            return True, "번개 에너지 회수!"

        if en_name == "Mystery Garden":
            hand_e = [c for c in p.hand if CARDS[c["card_id"]]["category"] == "energy"]
            psychic_cnt = sum(
                1 for s in ([p.active] if p.active else []) + list(p.bench)
                if s.card_def.get("type") == "Psychic"
            )
            if not hand_e:
                return False, "미스터리 가든은 패에서 에너지 1장을 트래쉬해야 사용할 수 있습니다."
            if psychic_cnt <= 0:
                return False, "내 필드에 초 포켓몬이 없습니다."
            self.stadium["used_turn"][pid] = self.turn_number
            ec = hand_e[0]
            p.hand = [c for c in p.hand if c["uid"] != ec["uid"]]
            p.discard.append(ec)
            need = max(0, psychic_cnt - len(p.hand))
            drawn = self._draw_cards(pid, need) if need > 0 else 0
            self._log(f"🏟️ [미스터리 가든]! 에너지 1장 트래쉬 후 패가 {psychic_cnt}장이 되도록 {drawn}장 뽑았습니다.", "trainer")
            return True, f"미스터리 가든 ({drawn}장 드로우)"

        if "once during each player's turn" in en_text:
            if "search" in en_text and p.deck:
                self.stadium["used_turn"][pid] = self.turn_number
                opts = self._dedup_card_options(
                    p.deck,
                    lambda cd: cd["category"] == "pokemon" and cd.get("stage") == "basic" and not cd.get("is_ex"),
                )
                if opts and len(p.bench) < self.max_bench_size(pid):
                    self.pending_prompts.append({
                        "pid": pid,
                        "type": "choose_card",
                        "effect": "deck_search_to_bench_basic",
                        "title": f"🏟️ {st_def['name']}: 벤치로 내보낼 기본 포켓몬 선택",
                        "options": opts,
                        "allow_skip": True,
                    })
                    return True, "스타디움 서치 발동!"
            if "draw" in en_text and p.deck:
                self.stadium["used_turn"][pid] = self.turn_number
                drawn = self._draw_cards(pid, 1)
                self._log(f"🏟️ [{st_def['name']}] 효과로 {drawn}장 뽑았습니다.", "trainer")
                return True, "스타디움 드로우!"

        return False, "이 스타디움은 상시 지속형(패시브) 스타디움입니다."

    # -------------------------------------------------------------------------
    # Combat Resolution (Confusion, Damage Modifiers, Tools, KOs, Checkup)
    # -------------------------------------------------------------------------
    def _resolve_combat_attack(self, pid: int, atk: dict, choices: Optional[dict] = None) -> None:
        p = self.players[pid]
        opp = self.players[1 - pid]
        attacker = p.active
        defender = opp.active
        if not attacker or not defender:
            return
        choices = choices if choices is not None else {}

        if not choices.get("_confusion_done"):
            choices["_confusion_done"] = True
            # 1. Confusion Coin Flip Check! (Real Offline Rule: Tails = fail + 30 damage counters on self!)
            if "confused" in attacker.statuses:
                if not self._flip_coin():
                    attacker.damage += 30
                    self._log(
                        f"😵 [{attacker.card_def['name']}] 혼란 판정: 동전 뒷면! 기술이 실패하고 자신에게 데미지 카운터 3개(30)가 올려집니다!",
                        "status",
                        {"type": "attack", "attacker_pid": pid, "damage": 0},
                    )
                    self._check_and_process_kos()
                    if self.phase != "game_over":
                        self._finish_turn_or_wait_prompts(pid)
                    return
                else:
                    self._log(f"🪙 [{attacker.card_def['name']}] 혼란 판정: 동전 앞면! 기술을 정상 발동합니다!", "status")
            # Lingering "flip a coin when trying to attack" effects (e.g. Sand Attack, Smokescreen)
            for eff in H.slot_effects(self, attacker, "attack_coin_fail"):
                coins = int(eff.get("coins", 1))
                if not all(self._flip_coin() for _ in range(coins)):
                    self._log(f"🪙 [{attacker.card_def['name']}] 동전 뒷면! 상대 기술 효과로 [{atk['name']}]이(가) 실패했습니다.", "status",
                              {"type": "attack", "attacker_pid": pid, "damage": 0})
                    self._finish_turn_or_wait_prompts(pid)
                    return
            choices["_pre_energies"] = list(attacker.attached_energies)
        pre_energies = choices.get("_pre_energies", list(attacker.attached_energies))

        # Interactive field-energy discard prompt for human players using Bellowing Thunder (극뢰격)
        if atk.get("en_name") == "Bellowing Thunder" and not p.is_ai and not choices.get("_bt_done"):
            sources = []
            slot_entries = [("active", p.active, True)] + [
                (f"bench:{i}", b, False) for i, b in enumerate(p.bench)
            ]
            total_basic = 0
            for tkey, sl, is_act in slot_entries:
                if not sl:
                    continue
                basics = [
                    {
                        "uid": e["uid"],
                        "card_id": e["card_id"],
                        "name": CARDS[e["card_id"]]["name"],
                        "energy_type": CARDS[e["card_id"]].get("energy_type", "Colorless"),
                    }
                    for e in sl.attached_energies
                    if CARDS[e["card_id"]].get("subtype") == "basic"
                ]
                if basics:
                    total_basic += len(basics)
                    sources.append({
                        "target": tkey,
                        "pokemon_name": sl.card_def["name"],
                        "pokemon_card_id": sl.card_id,
                        "is_active": is_act,
                        "energies": basics,
                    })
            if total_basic > 0:
                self.pending_prompts.append({
                    "pid": pid,
                    "type": "choose_field_energies",
                    "effect": "bellowing_thunder_discard",
                    "title": "⚡ 극뢰격: 트래쉬할 기본 에너지를 원하는 만큼 선택하세요 (장당 70 데미지)",
                    "damage_per_energy": 70,
                    "sources": sources,
                    "_atk": atk,
                    "_pre_energies": pre_energies,
                })
                choices["_bt_done"] = True
                return

        # 2. Ask the human player for every choice the attack text needs (targets, optional costs, ...)
        if not p.is_ai and atk.get("en_name") not in ("Bellowing Thunder", "Inferno X", "Phantom Dive"):
            from engine import attack_engine as AE
            pure = {k: v for k, v in choices.items() if not k.startswith("_")}
            miss = AE.plan_choices(self, pid, attacker, defender, atk, pure)
            if miss:
                options = []
                for o in miss["options"]:
                    sl = o.get("slot")
                    if sl is not None:
                        owner = H.owner_pid(self, sl)
                        label = f"{sl.card_def['name']} (HP {sl.current_hp(self, owner)}/{sl.effective_max_hp(self, owner)})"
                        options.append({"value": o["value"], "label": label, "card_id": sl.card_id})
                    else:
                        options.append({"value": o["value"], "label": o.get("label", str(o["value"]))})
                self.pending_prompts.insert(0, {
                    "pid": pid,
                    "type": "choose_option",
                    "effect": "attack_choice",
                    "title": f"⚔️ {atk['name']}: {miss['title']}",
                    "options": options,
                    "_key": miss["key"],
                    "_atk": atk,
                    "_choices": choices,
                })
                return

        # 3. Compute Raw Damage & Execute Attack Effects
        raw_dmg, notes, flags = resolve_attack_effects(self, pid, attacker, defender, atk, choices)
        self._finish_combat_attack(pid, atk, pre_energies, raw_dmg, notes, flags)

    def _finish_combat_attack(
        self,
        pid: int,
        atk: dict,
        pre_energies: List[dict],
        raw_dmg: int,
        notes: List[str],
        flags,
    ) -> None:
        if isinstance(flags, bool):
            flags = {"ignore_weak": flags, "ignore_res": flags}
        flags = flags or {}
        p = self.players[pid]
        opp = self.players[1 - pid]
        attacker = p.active
        defender = opp.active
        if not attacker:
            self._check_and_process_kos()
            if self.phase != "game_over":
                self._finish_turn_or_wait_prompts(pid)
            return
        self.current_attack = {"pid": pid, "attacker": attacker, "extra_prizes": int(flags.get("extra_prizes", 0)), "atk": atk}

        # Boomerang Energy check (returns to hand if discarded by an attack!)
        current_uids = {e["uid"] for e in attacker.attached_energies}
        for old_e in pre_energies:
            if old_e["uid"] not in current_uids and CARDS[old_e["card_id"]]["en_name"] == "Boomerang Energy":
                if any(d["uid"] == old_e["uid"] for d in p.discard):
                    p.discard = [d for d in p.discard if d["uid"] != old_e["uid"]]
                    attacker.attached_energies.append(old_e)
                    notes.append("부메랑 에너지 복귀")
            if (old_e["uid"] not in current_uids and CARDS[old_e["card_id"]]["en_name"] == "Nitro Fire Energy"
                    and H.is_type(self, attacker, "Fire") and any(d["uid"] == old_e["uid"] for d in p.discard)):
                p.discard = [d for d in p.discard if d["uid"] != old_e["uid"]]
                p.hand.append(old_e)
                notes.append("니트로 불꽃 에너지 패로 복귀")

        final_dmg = 0
        is_weak = False
        is_resist = False
        atk_type = attacker.card_def["type"]
        atk_name_ko = attacker.card_def["name"]
        def_name_ko = defender.card_def["name"] if defender else "-"

        if defender is not None and raw_dmg > 0 and not flags.get("nothing"):
            def_cdef = defender.card_def
            dmg = raw_dmg + H.attacker_bonus(self, pid, attacker, defender, atk, notes) - H.attacker_penalty(self, pid, attacker, defender)
            dmg = max(0, dmg)
            atk_types = H.pokemon_types(self, attacker)

            # Weakness & Resistance
            if not flags.get("ignore_weak"):
                weak = H.weakness_of(self, defender, pid)
                if weak and weak in atk_types:
                    mult = int(flags.get("weak_mult") or H.weakness_multiplier(self, pid))
                    dmg *= mult
                    is_weak = True
                    notes.append(f"약점 ×{mult}!")
            if not flags.get("ignore_res"):
                if def_cdef.get("resistance") and def_cdef.get("resistance") in atk_types:
                    dmg = max(0, dmg - 30)
                    is_resist = True
                    notes.append("저항력 -30")

            blocked = False
            if H.has_ability(self, attacker, "Azure Seas"):
                flags["ignore_def_effects"] = True
            if not flags.get("ignore_def_effects"):
                # Neutralization Zone (ACE SPEC Stadium): non-rulebox Pokemon prevent all damage from ex!
                if (self.active_stadium_en_name() == "Neutralization Zone" and attacker.card_def.get("is_ex")
                        and not H.is_rulebox(def_cdef)):
                    blocked = True
                    notes.append("뉴트럴존 데미지 무효!")
                elif defender.prevent_basic_noncolorless_next_turn and attacker.card_def.get("stage") == "basic" and atk_type != "Colorless":
                    blocked = True
                    notes.append("크라운오팔 방어!")
                elif H.damage_prevented(self, pid, attacker, defender, dmg, notes):
                    blocked = True
                if not blocked:
                    dmg -= H.defender_reduction(self, pid, attacker, defender, notes)
                    def_tool = defender.active_tool_def(self)
                    berry_map = {
                        "Occa Berry": "Fire", "Passho Berry": "Water", "Babiri Berry": "Metal",
                        "Colbur Berry": "Darkness", "Payapa Berry": "Psychic", "Haban Berry": "Dragon",
                    }
                    if def_tool and def_tool["en_name"] in berry_map and berry_map[def_tool["en_name"]] in atk_types:
                        dmg -= 60
                        notes.append(f"{def_tool['name']} -60")
                        opp.discard.append(defender.attached_tool)
                        defender.attached_tool = None

            final_dmg = 0 if blocked else max(0, dmg)
            was_full_hp = defender.damage == 0
            defender.damage += final_dmg
            if final_dmg > 0:
                H.apply_survival(self, defender, 1 - pid, was_full_hp, notes)
                defender.damaged_by_attack_turn = self.turn_number
                self.last_damage_taken[id(defender)] = final_dmg
                H.on_active_damaged(self, pid, attacker, defender, final_dmg, notes)

        # Post-damage effects of the attack ("heal the same amount", "switch this Pokémon", ...)
        for fn in flags.get("post", []) or []:
            try:
                fn(final_dmg)
            except Exception as ex:  # pragma: no cover - defensive
                self._log(f"⚠️ 기술 후속 효과 처리 오류: {ex}", "system")

        attacker.last_attack_turn = self.turn_number
        attacker.last_attack_name = atk.get("en_name")
        self.attack_history[pid][self.turn_number] = atk.get("en_name")

        # Discard Technical Machine if used
        if atk.get("is_tm_attack") and attacker.attached_tool:
            p.discard.append(attacker.attached_tool)
            attacker.attached_tool = None

        note_str = f" ({', '.join(notes)})" if notes else ""
        if final_dmg > 0:
            self._log(
                f"⚔️ {p.name}의 [{atk_name_ko}] → [{atk['name']}]! [{def_name_ko}]에게 {final_dmg} 데미지!{note_str}",
                "attack",
                {
                    "type": "attack",
                    "attacker_pid": pid,
                    "attack_name": atk["name"],
                    "attack_type": atk_type,
                    "damage": final_dmg,
                    "is_weak": is_weak,
                    "is_resist": is_resist,
                },
            )
        else:
            self._log(
                f"✨ {p.name}의 [{atk_name_ko}] → [{atk['name']}]!{note_str}",
                "attack",
                {"type": "attack", "attacker_pid": pid, "attack_name": atk["name"], "damage": 0},
            )

        self._check_and_process_kos(by_tera_attack=(attacker.card_def.get("is_tera", False)))
        self.current_attack = None
        if self.phase != "game_over":
            if self._offer_festival_second_attack(pid, attacker):
                return
            self._finish_turn_or_wait_prompts(pid)

    def _offer_festival_second_attack(self, pid: int, attacker) -> bool:
        """Festival Lead: with Festival Grounds in play the Pokémon may attack twice."""
        p, opp = self.players[pid], self.players[1 - pid]
        if (self.active_stadium_en_name() != "Festival Grounds" or p.active is not attacker or opp.active is None
                or not H.has_ability(self, attacker, "Festival Lead") or getattr(self, "festival_turn", -1) == self.turn_number
                or attacker.statuses and any(st in attacker.statuses for st in ("asleep", "paralyzed"))):
            return False
        atks = [a for a in attacker.get_usable_attacks(self) if self.can_pay_attack(pid, attacker, a)
                and not H.attack_blocked_reason(self, pid, attacker, a)]
        if not atks:
            return False
        self.festival_turn = self.turn_number
        opts = [{"value": str(i), "label": f"⚔️ {a['name']}"} for i, a in enumerate(atks)] + [{"value": "end", "label": "차례 종료"}]

        def cb(v):
            if v != "end" and v is not None and p.active is attacker and opp.active is not None:
                self._resolve_combat_attack(pid, atks[int(v)])
            else:
                self._finish_turn_or_wait_prompts(pid)

        self.pending_prompts.append({"pid": pid, "type": "choose_option", "effect": "callback",
                                     "title": "🎪 축제의 리드: 한 번 더 기술을 사용할까요?", "options": opts,
                                     "ai_value": "0", "_callback": cb})
        return True

    def _finish_turn_or_wait_prompts(self, ended_pid: int) -> None:
        if self.pending_prompts:
            self.after_prompts_end_turn_pid = ended_pid
        else:
            self._end_of_turn_sequence(ended_pid)

    def _check_and_process_kos(self, by_tera_attack: bool = False) -> None:
        """Checks BOTH Active AND Bench KOs for both players, handles Prize count modifiers & Prize slot prompts."""
        for victim_pid in (1 - self.active_player, self.active_player):
            victim = self.players[victim_pid]
            killer_pid = 1 - victim_pid
            killer = self.players[killer_pid]

            total_prizes_to_take = 0

            # 1. Check Bench KOs first
            surviving_bench: List[PokemonSlot] = []
            for b in victim.bench:
                if b.current_hp(self, victim_pid) <= 0:
                    pval = self._compute_ko_prize_value(victim_pid, b, is_active=False, by_tera_attack=False)
                    total_prizes_to_take += pval
                    self._move_ko_cards(victim_pid, b, False)
                    self._log(f"💥 {victim.name}의 벤치 [{b.card_def['name']}] 기절(KO)! (프라이즈 {pval}장)", "ko")
                else:
                    surviving_bench.append(b)
            victim.bench = surviving_bench

            # 2. Check Active KO
            if victim.active is not None and victim.active.current_hp(self, victim_pid) <= 0:
                ko_slot = victim.active
                pval = self._compute_ko_prize_value(victim_pid, ko_slot, is_active=True, by_tera_attack=by_tera_attack)
                total_prizes_to_take += pval

                # Heavy Baton check before discarding!
                tdef = ko_slot.active_tool_def(self)
                if tdef and tdef["en_name"] == "Heavy Baton" and ko_slot.card_def.get("retreat_cost", 0) >= 4 and victim.bench:
                    basic_es = [e for e in ko_slot.attached_energies if CARDS[e["card_id"]]["subtype"] == "basic"][:3]
                    b_uids = {e["uid"] for e in basic_es}
                    ko_slot.attached_energies = [e for e in ko_slot.attached_energies if e["uid"] not in b_uids]
                    victim.bench[0].attached_energies.extend(basic_es)

                victim.active = None
                self._move_ko_cards(victim_pid, ko_slot, True)
                self._log(
                    f"💥 {victim.name}의 배틀 포켓몬 [{ko_slot.card_def['name']}] 기절(KO)! (프라이즈 {pval}장)",
                    "ko",
                    {"type": "ko", "victim_pid": victim_pid, "prize_taken": pval},
                )

            # 3. Award Prizes sequentially starting from slot #1 (index 0 -> 1 -> ... -> 5)
            if total_prizes_to_take > 0:
                rem_indices = [i for i, c in enumerate(killer.prizes) if c is not None]
                taken_indices = rem_indices[:total_prizes_to_take]
                for idx in taken_indices:
                    pcard = killer.prizes[idx]
                    killer.prizes[idx] = None
                    killer.hand.append(pcard)
                    killer.prizes_taken += 1
                d_taken = self.prizes_taken_on_turn[killer_pid]
                d_taken[self.turn_number] = d_taken.get(self.turn_number, 0) + len(taken_indices)
                slot_labels = ", ".join(f"#{i + 1}" for i in taken_indices)
                self._log(
                    f"🎴 {killer.name} 님이 프라이즈 카드({slot_labels}) {len(taken_indices)}장을 순서대로 획득했습니다! (남은 프라이즈: {self.remaining_prizes_count(killer_pid)}장)",
                    "ko",
                )

                if self.remaining_prizes_count(killer_pid) == 0:
                    self._end_game(killer_pid, f"{killer.name} 님이 프라이즈 카드 6장을 모두 가져가 승리했습니다!")
                    return

            if victim.active is None and not victim.bench:
                self._end_game(killer_pid, f"{victim.name} 님의 필드에 남은 포켓몬이 없어 {killer.name} 님이 승리했습니다!")
                return

        # Trim bench first (e.g. if last Tera Pokémon was KO'd while Area Zero Underdepths is in play!)
        self._enforce_bench_limits()

        # 4. Immediately queue Active promotion for any player whose Active was KO'd (including mid-turn abilities/stadiums!)
        for check_pid in (1 - self.active_player, self.active_player):
            cp = self.players[check_pid]
            already_queued = any(
                pr.get("type") == "promote_active" and pr.get("pid") == check_pid
                for pr in self.pending_prompts
            )
            if cp.active is None and cp.bench and not already_queued:
                targets = [
                    {
                        "target": f"bench:{i}",
                        "name": b.card_def["name"],
                        "card_id": b.card_id,
                        "damage": b.damage,
                        "max_hp": b.effective_max_hp(self, check_pid),
                    }
                    for i, b in enumerate(cp.bench)
                ]
                self.pending_prompts.append({
                    "pid": check_pid,
                    "type": "promote_active",
                    "effect": "ko_promote",
                    "title": "⚔️ 배틀 포켓몬이 기절했습니다! 벤치에서 내보낼 포켓몬을 선택하세요",
                    "targets": targets,
                })

    def _move_ko_cards(self, victim_pid: int, slot: PokemonSlot, is_active: bool) -> None:
        victim = self.players[victim_pid]
        to_hand = H.on_knocked_out(self, victim_pid, slot, is_active)
        hand_uids = {c["uid"] for c in to_hand}
        for c in slot.all_cards_for_discard():
            (victim.hand if c["uid"] in hand_uids else victim.discard).append(c)
        if self.ko_suffered_on_turn[victim_pid] != self.turn_number:
            self.ko_cards_last_turn[victim_pid] = []
        self.ko_cards_last_turn[victim_pid].append(slot.card_id)
        self.ko_suffered_on_turn[victim_pid] = self.turn_number
        try:
            from engine.ability_ext import on_pokemon_ko
            on_pokemon_ko(self, victim_pid, slot, is_active)
        except ImportError:
            pass

    def _compute_ko_prize_value(self, victim_pid: int, slot: PokemonSlot, is_active: bool, by_tera_attack: bool) -> int:
        victim = self.players[victim_pid]
        val = int(slot.card_def.get("prize_value", 1))

        # Briar (+1 Prize if Tera Active KO when opponent had 2 prizes)
        if is_active and by_tera_attack and self.briar_active and victim_pid != self.active_player:
            val += 1

        # Lillie's Pearl (-1 Prize for Lillie's Pokemon)
        tdef = slot.active_tool_def(self)
        if tdef and tdef["en_name"] == "Lillie's Pearl" and slot.card_def.get("owner") == "Lillie":
            val = max(0, val - 1)

        # Legacy Energy (-1 Prize once per game)
        if not victim.legacy_energy_used and any(CARDS[e["card_id"]]["en_name"] == "Legacy Energy" for e in slot.attached_energies):
            victim.legacy_energy_used = True
            val = max(0, val - 1)
            self._log("🌈 ACE SPEC [레거시 에너지] 효과 발동! 상대가 가져가는 프라이즈가 1장 줄어듭니다!", "ability")

        return H.ko_prize_value(self, victim_pid, slot, is_active, val)

    def _end_of_turn_sequence(self, ended_pid: int) -> None:
        if self.phase == "game_over":
            return

        ended_p = self.players[ended_pid]

        if H.player_effects(self, ended_pid, "amarys") and len(ended_p.hand) >= 5:
            ended_p.discard.extend(ended_p.hand)
            ended_p.hand = []
            self._log(f"🎤 [네리네] 패가 5장 이상이므로 패를 모두 트래쉬합니다.", "trainer")

        # 1. End-of-turn Special Energy / TM discards (Ignition Energy, TM) & Powerglass trigger
        for sl in ([ended_p.active] if ended_p.active else []) + ended_p.bench:
            igs = [e for e in sl.attached_energies if CARDS[e["card_id"]]["en_name"] == "Ignition Energy"]
            if igs:
                ig_uids = {e["uid"] for e in igs}
                sl.attached_energies = [e for e in sl.attached_energies if e["uid"] not in ig_uids]
                ended_p.discard.extend(igs)
            if sl.attached_tool and CARDS[sl.attached_tool["card_id"]].get("is_tm"):
                ended_p.discard.append(sl.attached_tool)
                sl.attached_tool = None

        if ended_p.active:
            ptool = ended_p.active.active_tool_def(self)
            if ptool and ptool["en_name"] == "Powerglass":
                basic_e = next((c for c in ended_p.discard if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]]["subtype"] == "basic"), None)
                if basic_e:
                    ended_p.discard = [c for c in ended_p.discard if c["uid"] != basic_e["uid"]]
                    ended_p.active.attached_energies.append(basic_e)
                    self._log(f"⏳ [힘의 모래시계] 효과로 [{ended_p.active.card_def['name']}]에게 기본 에너지를 붙였습니다.", "trainer")

        # 1b. "At the end of your opponent's next turn" effects of attacks
        for pid_e in (0, 1):
            pl = self.players[pid_e]
            for sl in H.all_slots(pl):
                for eff in H.slot_effects(self, sl, "eot_counters"):
                    sl.damage += int(eff.get("amount", 0))
                    self._log(f"⏳ 기술 효과! [{sl.card_def['name']}]에게 데미지 카운터가 올려집니다.", "status")
                if H.slot_effects(self, sl, "eot_ko"):
                    sl.damage = max(sl.damage, sl.effective_max_hp(self, pid_e) + 9999)
                    self._log(f"⏳ 기술 효과! [{sl.card_def['name']}]이(가) 기절합니다.", "status")
                elif H.slot_effects(self, sl, "eot_discard"):
                    self.bounce_slot(pid_e, sl, "discard", keep_attached=True)
        try:
            from engine.ability_ext import on_end_of_turn
            on_end_of_turn(self, ended_pid)
        except ImportError:
            pass

        # 2. Cure Paralysis on ended_pid's Active
        if ended_p.active and "paralyzed" in ended_p.active.statuses:
            ended_p.active.statuses = [s for s in ended_p.active.statuses if s != "paralyzed"]
            self._log(f"✨ [{ended_p.active.card_def['name']}] 마비 상태가 해제되었습니다.", "status")

        # 3. Pokémon Checkup (Poison, Burn, Sleep)
        st_en = self.active_stadium_en_name()
        for pid in (0, 1):
            p = self.players[pid]
            if not p.active:
                continue
            sl = p.active
            if sl.is_immune_to_status(self):
                sl.clear_statuses()
                continue
            if "poisoned" in sl.statuses:
                pdmg = 30 if (st_en == "Perilous Jungle" and sl.card_def.get("type") != "Darkness") else 10
                pdmg = H.checkup_poison_damage(self, pid, sl, pdmg)
                sl.damage += pdmg
                self._log(f"☠️ 포켓몬 체크: [{sl.card_def['name']}] 독 데미지 {pdmg}!", "status")
            if "burned" in sl.statuses and sl.current_hp(self, pid) > 0:
                bdmg = H.checkup_burn_damage(self, pid, sl, 20)
                sl.damage += bdmg
                if self._flip_coin():
                    sl.statuses = [s for s in sl.statuses if s != "burned"]
                    self._log(f"🔥 포켓몬 체크: [{sl.card_def['name']}] 화상 {bdmg}! (동전 앞면으로 회복)", "status")
                else:
                    self._log(f"🔥 포켓몬 체크: [{sl.card_def['name']}] 화상 {bdmg}!", "status")
            if "asleep" in sl.statuses and sl.current_hp(self, pid) > 0:
                if self._flip_coin():
                    sl.statuses = [s for s in sl.statuses if s != "asleep"]
                    self._log(f"💤 포켓몬 체크: [{sl.card_def['name']}] 동전 앞면! 잠에서 깨어났습니다.", "status")

        H.checkup_extras(self)
        self._check_and_process_kos()
        if self.phase == "game_over":
            return

        # 4. Queue Active promotion if needed (avoid duplicating if _check_and_process_kos already queued it)
        need_promote = any(pr.get("type") == "promote_active" for pr in self.pending_prompts)
        for check_pid in (1 - ended_pid, ended_pid):
            cp = self.players[check_pid]
            already_queued = any(
                pr.get("type") == "promote_active" and pr.get("pid") == check_pid
                for pr in self.pending_prompts
            )
            if cp.active is None and cp.bench and not already_queued:
                need_promote = True
                targets = [
                    {
                        "target": f"bench:{i}",
                        "name": b.card_def["name"],
                        "card_id": b.card_id,
                        "damage": b.damage,
                        "max_hp": b.effective_max_hp(self, check_pid),
                    }
                    for i, b in enumerate(cp.bench)
                ]
                self.pending_prompts.append({
                    "pid": check_pid,
                    "type": "promote_active",
                    "effect": "ko_promote",
                    "title": "⚔️ 배틀 포켓몬이 기절했습니다! 벤치에서 내보낼 포켓몬을 선택하세요",
                    "targets": targets,
                })

        if need_promote or self.pending_prompts:
            if need_promote:
                self.phase = "promote"
            self.after_promote_next_turn = True
            self.after_prompts_end_turn_pid = ended_pid
            return

        self._begin_next_turn(1 - ended_pid)

    # -------------------------------------------------------------------------
    # Interactive Prompt Responses
    # -------------------------------------------------------------------------
    def _handle_prompt_response(self, pid: int, action: dict, prompt: dict) -> Tuple[bool, str]:
        if action.get("type") != "prompt_response":
            return False, "현재 표시된 선택 창을 먼저 완료해주세요."

        p = self.players[pid]
        opp = self.players[1 - pid]
        ptype = prompt["type"]
        eff = prompt["effect"]

        if ptype == "choose_order":
            choice = action.get("choice", "first")
            self.first_player = pid if choice == "first" else (1 - pid)
            self.active_player = self.first_player
            self.pending_prompts.pop(0)
            label_ko = "선공" if choice == "first" else "후공"
            self._log(f"⚡ {p.name} 님이 [{label_ko}]을 선택했습니다! ({self.players[self.first_player].name} 선공)", "system")
            self._begin_opening_hands_and_setup()
            return True, f"{label_ko} 선택 완료"

        if ptype == "choose_option":
            val = action.get("value")
            valid = {str(o["value"]) for o in prompt.get("options", [])}
            if val is None or str(val) not in valid:
                return False, "목록에서 하나를 선택하세요."
            val = next(o["value"] for o in prompt["options"] if str(o["value"]) == str(val))
            self.pending_prompts.pop(0)
            if eff == "attack_choice":
                ch = prompt["_choices"]
                ch[prompt["_key"]] = val
                self._resolve_combat_attack(pid, prompt["_atk"], ch)
                return True, "선택 완료"
            cb = prompt.get("_callback")
            if callable(cb):
                cb(val)
            try:
                from engine.ability_ext import handle_option_prompt
                handle_option_prompt(self, pid, prompt, val)
            except ImportError:
                pass
            self._check_and_process_kos()
            self._resume_if_turn_waiting()
            return True, "선택 완료"

        if ptype == "choose_mulligan_draw":
            cnt = max(0, min(int(action.get("count", 0)), prompt["max_cards"]))
            self.pending_prompts.pop(0)
            if cnt > 0:
                drawn = self._draw_cards(pid, cnt)
                self._log(f"🎁 {p.name} 님이 멀리건 보너스로 카드를 {drawn}장 추가로 뽑았습니다.", "system")
            else:
                self._log(f"🎁 {p.name} 님이 멀리건 보너스 카드를 뽑지 않기로 선택했습니다.", "system")
            self._start_first_turn()
            return True, "멀리건 선택 완료"

        if ptype == "choose_prizes":
            indices = action.get("slot_indices", [])
            req = prompt["count"]
            avail = set(prompt["available_slots"])
            if action.get("auto"):
                indices = prompt["available_slots"][:req]
            if not isinstance(indices, list) or len(set(indices)) != req or not all(int(i) in avail for i in indices):
                return False, f"남은 프라이즈 중 정확히 {req}장을 선택해주세요."
            self.pending_prompts.pop(0)
            for idx in [int(i) for i in indices]:
                pcard = p.prizes[idx]
                p.prizes[idx] = None
                p.hand.append(pcard)
                p.prizes_taken += 1
            self._log(f"🎴 {p.name} 님이 선택한 위치의 프라이즈 카드 {req}장을 획득했습니다!", "ko")
            if self.remaining_prizes_count(pid) == 0:
                self._end_game(pid, f"{p.name} 님이 프라이즈 6장을 모두 획득하여 승리했습니다!")
                return True, "승리!"
            self._resume_if_turn_waiting()
            return True, "프라이즈 획득 완료"

        if ptype == "promote_active":
            target = action.get("target")
            if not isinstance(target, str) or not target.startswith("bench:"):
                return False, "벤치 포켓몬을 선택하세요."
            idx = int(target.split(":")[1])
            if not (0 <= idx < len(p.bench)):
                return False, "유효하지 않은 벤치 슬롯입니다."
            promoted = p.bench.pop(idx)
            p.active = promoted
            self.on_active_changed(pid, None, promoted)
            self.pending_prompts.pop(0)
            self._log(f"⚔️ {p.name} → 새로운 배틀 포켓몬 [{promoted.card_def['name']}] 출전!", "action")
            self._resume_if_turn_waiting()
            return True, "출전 완료"

        if ptype == "choose_own_pokemon":
            target = action.get("target")
            valid_t = {t["target"] for t in prompt["targets"]}
            if target not in valid_t:
                return False, "유효한 대상 포켓몬을 선택하세요."
            slot = self._get_slot(pid, target)
            if not slot:
                return False, "대상을 찾을 수 없습니다."
            self.pending_prompts.pop(0)

            if eff == "switch_item":
                idx = int(target.split(":")[1])
                old_active = p.active
                if old_active:
                    old_active.clear_combat_effects()
                p.active = p.bench[idx]
                if old_active:
                    p.bench[idx] = old_active
                else:
                    p.bench.pop(idx)
                self.on_active_changed(pid, old_active, p.active)
                self._log(f"🔄 {p.name} → [{p.active.card_def['name']}] 배틀필드 교체!", "trainer")
            elif eff == "attach_specific_card":
                c_inst = prompt["card_inst"]
                slot.attached_energies.append(c_inst)
                self._log(f"⚡ [{slot.card_def['name']}]에게 [{CARDS[c_inst['card_id']]['name']}]을(를) 붙였습니다.", "trainer")
            elif eff == "rare_candy_pick_basic":
                # Now pick matching Stage 2 in hand!
                s2_opts = [
                    {"uid": h["uid"], "card_id": h["card_id"], "name": CARDS[h["card_id"]]["name"]}
                    for h in p.hand
                    if CARDS[h["card_id"]]["category"] == "pokemon"
                    and can_rare_candy_evolve(slot.card_def["en_name"], CARDS[h["card_id"]])
                ]
                if len(s2_opts) == 1:
                    chosen_uid = s2_opts[0]["uid"]
                    s2_inst = next(h for h in p.hand if h["uid"] == chosen_uid)
                    p.hand = [h for h in p.hand if h["uid"] != chosen_uid]
                    old_n = slot.card_def["name"]
                    slot.evolve(s2_inst, self.turn_number)
                    self._log(f"🍬 [이상한사탕]! [{old_n}]이(가) 단숨에 [{slot.card_def['name']}](으)로 2진화했습니다!", "evolve", {
                        "type": "evolve", "pid": pid, "target": target
                    })
                    trigger_on_evolve_ability(self, pid, slot)
                    self._enforce_bench_limits()
                elif len(s2_opts) > 1:
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_hand_stage2",
                        "effect": f"rare_candy_apply:{target}",
                        "title": "🍬 이상한사탕: 진화시킬 패의 2진화 포켓몬 선택",
                        "options": s2_opts,
                    })
            elif eff == "wallys_compassion":
                healed = slot.damage
                slot.damage = 0
                returned_energies = list(slot.attached_energies)
                slot.attached_energies = []
                p.hand.extend(returned_energies)
                self._log(
                    f"💚 [민진의 헤아림]! [{slot.card_def['name']}]의 HP를 {healed} 모두 회복하고 붙어 있던 에너지 {len(returned_energies)}장을 패로 되돌렸습니다!",
                    "trainer",
                )
            elif eff == "scoop_up_cyclone":
                all_back = slot.all_cards_for_discard()
                p.hand.extend(all_back)
                if target == "active":
                    p.active = None
                    if p.bench:
                        self.pending_prompts.insert(0, {
                            "pid": pid,
                            "type": "promote_active",
                            "effect": "promote_active",
                            "title": "🌪️ 포켓몬 회수 사이클론: 새로 배틀필드에 내보낼 벤치 포켓몬 선택",
                            "targets": [
                                {"target": f"bench:{i}", "name": b.card_def["name"], "card_id": b.card_id, "damage": b.damage, "max_hp": b.effective_max_hp(self, pid)}
                                for i, b in enumerate(p.bench)
                            ],
                        })
                elif target.startswith("bench:"):
                    p.bench.pop(int(target.split(":")[1]))
                self._log(f"🌪️ [포켓몬 회수 사이클론]! [{slot.card_def['name']}]과(와) 붙어 있던 모든 카드({len(all_back)}장)를 패로 되돌렸습니다!", "trainer")
            elif eff == "scramble_switch":
                idx = int(target.split(":")[1])
                old_active = p.active
                if old_active:
                    old_active.clear_combat_effects()
                new_active = p.bench[idx]
                moved_e = list(old_active.attached_energies) if old_active else []
                if old_active:
                    old_active.attached_energies = []
                new_active.attached_energies.extend(moved_e)
                p.active = new_active
                if old_active:
                    p.bench[idx] = old_active
                else:
                    p.bench.pop(idx)
                self._log(f"🔀 [스크램블 스위치]! [{new_active.card_def['name']}] 교체 출전 및 에너지 {len(moved_e)}장 이동!", "trainer")
            elif eff == "energy_switch_from":
                e_idx = next((i for i, e in enumerate(slot.attached_energies) if CARDS[e["card_id"]].get("subtype") == "basic"), None)
                if e_idx is not None:
                    ec = slot.attached_energies.pop(e_idx)
                    dests = [t for t in self._list_own_targets(pid, damaged_only=False) if t["target"] != target]
                    if dests:
                        self.pending_prompts.insert(0, {
                            "pid": pid,
                            "type": "choose_own_pokemon",
                            "effect": "attach_specific_card",
                            "card_inst": ec,
                            "title": f"⚡ 에너지 갈아 달기 (2/2): [{CARDS[ec['card_id']]['name']}]을(를) 옮겨 붙일 내 포켓몬 선택",
                            "targets": dests,
                        })
                    else:
                        slot.attached_energies.append(ec)
            elif eff == "mistys_vitality_target":
                waters = [c for c in p.deck if c["card_id"] == "energy-water"][:4]
                w_uids = {c["uid"] for c in waters}
                p.deck = [c for c in p.deck if c["uid"] not in w_uids]
                slot.attached_energies.extend(waters)
                self.rng.shuffle(p.deck)
                self._log(f"💧 [이슬의 활력]! [{slot.card_def['name']}]에게 덱에서 기본 물 에너지 {len(waters)}장을 붙였습니다!", "trainer")
            elif eff.startswith("generic_heal:"):
                parts = eff.split(":")
                amt = int(parts[1])
                slot.damage = max(0, slot.damage - amt)
                if parts[2] == "cure":
                    slot.clear_statuses()
                self._log(f"💖 [{slot.card_def['name']}] HP {amt} 회복!", "trainer")
            self._resume_if_turn_waiting()
            return True, "선택 완료"

        if ptype == "choose_hand_stage2":
            uid = action.get("uid")
            s2_inst = next((h for h in p.hand if h["uid"] == uid), None)
            if not s2_inst:
                return False, "카드를 찾을 수 없습니다."
            target = eff.split(":", 1)[1]
            slot = self._get_slot(pid, target)
            self.pending_prompts.pop(0)
            if slot:
                p.hand = [h for h in p.hand if h["uid"] != uid]
                slot.evolve(s2_inst, self.turn_number)
                self._log(f"🍬 [이상한사탕] → [{slot.card_def['name']}] 2진화!", "evolve", {"type": "evolve", "pid": pid})
                trigger_on_evolve_ability(self, pid, slot)
                self._enforce_bench_limits()
            return True, "2진화 완료"

        if ptype == "choose_opp_bench":
            target = action.get("target")
            valid_t = {t["target"] for t in prompt["targets"]}
            if target not in valid_t:
                return False, "상대 벤치 포켓몬을 선택하세요."
            idx = int(target.split(":")[1])
            self.pending_prompts.pop(0)
            old_opp = opp.active
            if old_opp:
                old_opp.clear_combat_effects()
            opp.active = opp.bench[idx]
            if old_opp:
                opp.bench[idx] = old_opp
            else:
                opp.bench.pop(idx)
            self.on_active_changed(1 - pid, old_opp, opp.active)
            self._log(f"🕶️ 상대의 [{opp.active.card_def['name']}]을(를) 배틀필드로 끌어냈습니다!", "trainer")

            if eff == "prime_catcher_opp" and p.bench:
                self.queue_self_bench_switch_prompt(pid, "🎯 프라임캐처 (2/2): 내 배틀 포켓몬과 교체할 내 벤치 포켓몬을 선택하세요")
            return True, "상대 교체 완료"

        if ptype == "choose_opp_any":
            target = action.get("target")
            valid_t = {t["target"] for t in prompt["targets"]}
            if target not in valid_t:
                return False, "상대 포켓몬을 선택하세요."
            opp_slot = self._get_slot(1 - pid, target)
            self.pending_prompts.pop(0)
            if opp_slot:
                if eff.startswith("cursed_blast:"):
                    _, rest = eff.split(":", 1)
                    src_key, dmg_str = rest.rsplit(":", 1)
                    counters_dmg = int(dmg_str)
                    src_slot = self._get_slot(pid, src_key)
                    if not (target.startswith("bench:") and self.active_stadium_en_name() == "Battle Cage"):
                        opp_slot.damage += counters_dmg
                    self._log(
                        f"👻 [커스드봄]! 상대 [{opp_slot.card_def['name']}]에게 데미지 카운터 {counters_dmg // 10}개({counters_dmg})를 올렸습니다!",
                        "ability",
                    )
                    if src_slot:
                        src_slot.damage = 9999  # Self KO!
                    self._check_and_process_kos()
                elif eff.startswith("place_counters:"):
                    amt = int(eff.split(":")[1])
                    if not (target.startswith("bench:") and self.active_stadium_en_name() == "Battle Cage"):
                        opp_slot.damage += amt
                    self._log(f"🧠 상대 [{opp_slot.card_def['name']}]에게 데미지 카운터 {amt // 10}개를 옮겼습니다!", "ability")
                    self._check_and_process_kos()
            self._resume_if_turn_waiting()
            return True, "효과 적용 완료"

        if ptype == "discard_hand_cards":
            uids = action.get("uids", [])
            req = prompt["count"]
            if not isinstance(uids, list) or len(set(uids)) != req:
                return False, f"패에서 카드 {req}장을 선택하세요."
            hand_map = {c["uid"]: c for c in p.hand}
            if not all(u in hand_map for u in uids):
                return False, "선택한 카드가 패에 없습니다."
            disc = [hand_map[u] for u in uids]
            p.hand = [c for c in p.hand if c["uid"] not in set(uids)]
            p.discard.extend(disc)
            self.pending_prompts.pop(0)

            if eff == "ultra_ball_cost":
                opts = self._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon")
                if opts:
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_card",
                        "effect": "deck_search_pokemon",
                        "title": "🟡 하이퍼볼: 덱에서 가져올 포켓몬 1장을 선택하세요",
                        "options": opts,
                        "allow_skip": True,
                    })
                else:
                    self.rng.shuffle(p.deck)
            elif eff == "secret_box_cost":
                for sub_key, sub_label in (("item", "아이템"), ("tool", "포켓몬의 도구"), ("supporter", "서포터"), ("stadium", "스타디움")):
                    opts = self._dedup_card_options(
                        p.deck, lambda cd, sk=sub_key: cd["category"] == "trainer" and cd.get("subtype") == sk
                    )
                    if opts:
                        self.pending_prompts.append({
                            "pid": pid,
                            "type": "choose_card",
                            "effect": "deck_search_any",
                            "title": f"🎁 시크릿박스: 패로 가져올 [{sub_label}] 선택",
                            "options": opts,
                            "allow_skip": True,
                        })
            elif callable(prompt.get("_callback")):
                prompt["_callback"](disc)
            elif eff == "zoroark_trade_draw2":
                drawn = self._draw_cards(pid, 2)
                self._log(f"🦊 [거래] 특성 발동! 1장 트래쉬 후 {drawn}장 뽑았습니다.", "ability")
            elif eff == "iris_draw6":
                need = max(0, 6 - len(p.hand))
                drawn = self._draw_cards(pid, need) if need > 0 else 0
                self._log(f"🐉 [아이리스의 투지]! 1장 트래쉬 후 패가 6장이 되도록 {drawn}장 뽑았습니다.", "trainer")
            elif eff == "perrin_swap":
                # Move chosen Pokémon from discard back to deck (Perrin returns to deck, not discard!)
                disc_uids = {c["uid"] for c in disc}
                p.discard = [c for c in p.discard if c["uid"] not in disc_uids]
                p.deck.extend(disc)
                self.rng.shuffle(p.deck)
                opts = self._dedup_card_options(p.deck, lambda cd: cd["category"] == "pokemon")
                for i in range(len(disc)):
                    if opts:
                        self.pending_prompts.append({
                            "pid": pid,
                            "type": "choose_card",
                            "effect": "deck_search_pokemon",
                            "title": f"📷 세류 ({i + 1}/{len(disc)}): 덱에서 패로 가져올 포켓몬 선택",
                            "options": opts,
                            "allow_skip": True,
                        })
            return True, "트래쉬 완료"

        if ptype == "choose_discard_card":
            cid = action.get("card_id")
            if cid == "skip" and prompt.get("allow_skip"):
                self.pending_prompts.pop(0)
                if eff.startswith("multi_discard_to_deck:"):
                    self.rng.shuffle(p.deck)
                return True, "선택 종료"
            found = next((c for c in reversed(p.discard) if c["card_id"] == cid), None)
            if not found:
                return False, "트래쉬에서 카드를 찾을 수 없습니다."
            p.discard = [c for c in p.discard if c["uid"] != found["uid"]]
            self.pending_prompts.pop(0)

            if eff.startswith("multi_discard_to_deck:"):
                p.deck.append(found)
                self._log(f"♻️ 트래쉬에서 [{CARDS[cid]['name']}]을(를) 덱으로 되돌렸습니다.", "trainer")
                rem = int(prompt.get("remaining", 1)) - 1
                next_pool = [c for c in p.discard if CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic"]
                if rem > 0 and next_pool:
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_discard_card",
                        "effect": eff,
                        "remaining": rem,
                        "title": f"♻️ 에너지 리사이클: 덱으로 되돌릴 기본 에너지 선택 (남은 선택 {rem}장)",
                        "options": self._dedup_card_options(next_pool),
                        "allow_skip": True,
                    })
                else:
                    self.rng.shuffle(p.deck)
                return True, "덱 복귀 완료"

            p.hand.append(found)
            self._log(f"🛏️ 트래쉬에서 [{CARDS[cid]['name']}]을(를) 패로 회수했습니다.", "trainer")
            if eff.startswith("multi_discard_to_hand:"):
                mode = eff.split(":", 1)[1]
                rem = int(prompt.get("remaining", 1)) - 1
                if mode == "pkm_or_basic_energy":
                    next_pool = [
                        c for c in p.discard
                        if CARDS[c["card_id"]]["category"] == "pokemon"
                        or (CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic")
                    ]
                else:
                    next_pool = [
                        c for c in p.discard
                        if (CARDS[c["card_id"]]["category"] == "pokemon" and not CARDS[c["card_id"]].get("is_ex") and not CARDS[c["card_id"]].get("is_mega"))
                        or (CARDS[c["card_id"]]["category"] == "energy" and CARDS[c["card_id"]].get("subtype") == "basic")
                    ]
                if rem > 0 and next_pool:
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_discard_card",
                        "effect": eff,
                        "remaining": rem,
                        "title": f"🎣 트래쉬 회수 계속 (남은 선택 최대 {rem}장 · 넘기기 가능)",
                        "options": self._dedup_card_options(next_pool),
                        "allow_skip": True,
                    })
            return True, "회수 완료"

        if ptype == "choose_field_energies":
            uids = action.get("energy_uids", [])
            if not isinstance(uids, list):
                return False, "트래쉬할 에너지를 올바르게 선택하세요."
            uid_set = set(uids)
            valid_uids = {
                e["uid"]
                for src in prompt.get("sources", [])
                for e in src.get("energies", [])
            }
            if not uid_set.issubset(valid_uids):
                return False, "선택한 에너지 중 유효하지 않은 카드가 있습니다."

            discarded = []
            own_slots = ([p.active] if p.active else []) + list(p.bench)
            for sl in own_slots:
                keep = []
                for e in sl.attached_energies:
                    if e["uid"] in uid_set:
                        discarded.append(e)
                        p.discard.append(e)
                    else:
                        keep.append(e)
                sl.attached_energies = keep

            self.pending_prompts.pop(0)
            cnt = len(discarded)
            dmg_per = int(prompt.get("damage_per_energy", 70))
            notes = [f"기본 에너지 {cnt}장 트래쉬 ({dmg_per}×{cnt})"]
            self._finish_combat_attack(
                pid,
                prompt["_atk"],
                prompt.get("_pre_energies", []),
                dmg_per * cnt,
                notes,
                False,
            )
            return True, f"에너지 {cnt}장 트래쉬 후 공격!"

        if ptype == "choose_card":
            chosen_cid = action.get("card_id")
            if chosen_cid == "skip" and prompt.get("allow_skip"):
                self.pending_prompts.pop(0)
                self.rng.shuffle(p.deck)
                return True, "건너뜀"

            valid_ids = {o["card_id"] for o in prompt["options"]}
            if chosen_cid not in valid_ids:
                return False, "목록에 있는 카드를 선택하세요."

            if eff == "deck_to_discard":
                found = next((c for c in p.deck if c["card_id"] == chosen_cid), None)
                self.pending_prompts.pop(0)
                if found:
                    p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                    p.discard.append(found)
                    self._log(f"🌀 덱에서 [{CARDS[chosen_cid]['name']}]을(를) 트래쉬했습니다.", "trainer")
                self.rng.shuffle(p.deck)
                self._sync_deck_search_prompts(pid)
                return True, "덱 트래쉬 완료"

            if eff == "brocks_scouting_1":
                found = next((c for c in p.deck if c["card_id"] == chosen_cid), None)
                self.pending_prompts.pop(0)
                if found:
                    p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                    p.hand.append(found)
                    self._log(f"🪨 [웅의 스카우트]로 [{CARDS[chosen_cid]['name']}]을(를) 패로 가져왔습니다.", "trainer")
                    if CARDS[chosen_cid].get("stage") == "basic":
                        opts2 = self._dedup_card_options(
                            p.deck,
                            lambda cd: cd["category"] == "pokemon" and cd.get("stage") == "basic",
                        )
                        if opts2:
                            self.pending_prompts.insert(0, {
                                "pid": pid,
                                "type": "choose_card",
                                "effect": "deck_search_pokemon",
                                "title": "🪨 웅의 스카우트 (2/2): 추가로 패로 가져올 기본 포켓몬 1장 선택 (넘기기 가능)",
                                "options": opts2,
                                "allow_skip": True,
                            })
                            return True, "웅의 스카우트 2번째 기본 포켓몬 선택"
                self.rng.shuffle(p.deck)
                return True, "웅의 스카우트 완료"

            if eff.startswith("bug_catching_set:"):
                step_num = int(eff.split(":")[1])
                top_uids = set(prompt.get("top_uids", []))
                found = next((c for c in p.deck if c["uid"] in top_uids and c["card_id"] == chosen_cid), None)
                self.pending_prompts.pop(0)
                if not found:
                    self.rng.shuffle(p.deck)
                    return True, "대상 소진"
                p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                p.hand.append(found)
                top_uids.discard(found["uid"])
                self._log(f"🪲 {p.name} 님이 [곤충채집세트]로 [{CARDS[chosen_cid]['name']}]을(를) 패로 가져왔습니다.", "trainer")
                if step_num == 1:
                    rem_top = [c for c in p.deck if c["uid"] in top_uids]
                    match_fn = lambda cd: (cd["category"] == "pokemon" and cd.get("type") == "Grass") or cd["id"] == "energy-grass"
                    opts2 = self._dedup_card_options(rem_top, match_fn)
                    if opts2:
                        self.pending_prompts.insert(0, {
                            "pid": pid,
                            "type": "choose_card",
                            "effect": "bug_catching_set:2",
                            "top_uids": list(top_uids),
                            "title": "🪲 곤충채집세트 (2/2): 추가로 가져올 카드 1장 선택 (넘기기 가능)",
                            "options": opts2,
                            "allow_skip": True,
                        })
                        return True, "곤충채집세트 2번째 선택"
                self.rng.shuffle(p.deck)
                return True, "곤충채집세트 완료"

            if eff == "last_ditch_supporter":
                found = next((c for c in p.deck if c["card_id"] == chosen_cid), None)
                self.pending_prompts.pop(0)
                if found:
                    p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                    p.hand.append(found)
                    self.last_ditch_used_turn = self.turn_number
                    self._log(f"🐱 {p.name} 님이 [비장의 수단 캐치]로 [{CARDS[chosen_cid]['name']}]을(를) 패로 가져왔습니다!", "ability")
                self.rng.shuffle(p.deck)
                return True, "비장의 수단 캐치 완료"

            if eff == "crispin_pick_1":
                found = next((c for c in p.deck if c["card_id"] == chosen_cid), None)
                self.pending_prompts.pop(0)
                if not found:
                    self.rng.shuffle(p.deck)
                    return True, "대상 소진"
                p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                p.hand.append(found)
                first_type = CARDS[chosen_cid].get("energy_type")
                c1_name = CARDS[chosen_cid]["name"]
                opts2 = self._dedup_card_options(
                    p.deck,
                    lambda cd, ft=first_type: (
                        cd["category"] == "energy"
                        and cd.get("subtype") == "basic"
                        and cd.get("energy_type") != ft
                    ),
                )
                if opts2 and (p.active or p.bench):
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_card",
                        "effect": "crispin_pick_2",
                        "title": f"🍳 하솔 (2/2): 내 포켓몬에게 붙일 다른 타입의 기본 에너지 선택 (패 획득: [{c1_name}])",
                        "options": opts2,
                        "allow_skip": True,
                    })
                    self._log(f"🍳 {p.name} 님이 [하솔]로 [{c1_name}]을(를) 패로 가져왔습니다.", "trainer")
                    return True, "하솔: 부착할 에너지 선택"
                self.rng.shuffle(p.deck)
                self._log(f"🍳 {p.name} 님이 [하솔]로 [{c1_name}]을(를) 패로 가져왔습니다!", "trainer")
                return True, "하솔 완료"

            if eff == "crispin_pick_2":
                found = next((c for c in p.deck if c["card_id"] == chosen_cid), None)
                self.pending_prompts.pop(0)
                if not found:
                    self.rng.shuffle(p.deck)
                    return True, "대상 소진"
                p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                self.rng.shuffle(p.deck)
                c2_name = CARDS[chosen_cid]["name"]
                if p.active or p.bench:
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_own_pokemon",
                        "effect": "attach_specific_card",
                        "card_inst": found,
                        "title": f"🍳 하솔: [{c2_name}]을(를) 붙일 내 포켓몬을 선택하세요",
                        "targets": self._list_own_targets(pid, damaged_only=False),
                    })
                    return True, "하솔: 에너지 부착 대상 포켓몬 선택"
                p.hand.append(found)
                return True, "하솔 완료"

            if eff == "recon_directive_top2":
                top2 = p.deck[:2]
                picked = next((c for c in top2 if c["card_id"] == chosen_cid), top2[0])
                others = [c for c in top2 if c["uid"] != picked["uid"]]
                p.deck = p.deck[2:] + others  # Put unpicked card at bottom of deck!
                p.hand.append(picked)
                self.pending_prompts.pop(0)
                self._log(f"🐉 [정찰지령] 1장을 패로 가져오고 나머지 1장을 덱 아래에 놓았습니다.", "ability")
                return True, "정찰지령 완료"

            if eff == "put_on_top_deck":
                found = next((c for c in p.deck if c["card_id"] == chosen_cid), None)
                if not found:
                    return False, "덱에 해당 카드가 없습니다."
                p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
                self.rng.shuffle(p.deck)
                p.deck.insert(0, found)
                self.pending_prompts.pop(0)
                if prompt.get("remaining", 1) > 1 and len(p.deck) >= 2:
                    opts = self._dedup_card_options(p.deck[1:])
                    self.pending_prompts.insert(0, {
                        "pid": pid,
                        "type": "choose_card",
                        "effect": "put_on_top_deck_second",
                        "title": "💻 암호마니아의 해독 (2/2): 두 번째로 덱 위에 놓을 카드 선택",
                        "options": opts,
                        "allow_skip": False,
                    })
                return True, "덱 위에 고정"

            if eff == "put_on_top_deck_second":
                top_first = p.deck[0]
                rest = p.deck[1:]
                found = next((c for c in rest if c["card_id"] == chosen_cid), None)
                if found:
                    rest = [c for c in rest if c["uid"] != found["uid"]]
                    self.rng.shuffle(rest)
                    p.deck = [top_first, found] + rest
                self.pending_prompts.pop(0)
                self._log(f"💻 {p.name} 님이 [암호마니아의 해독]으로 덱을 섞고 원하는 카드 2장을 덱 맨 위에 놓았습니다!", "trainer")
                return True, "암호마니아 완료"

            search_pool = p.deck
            if eff.startswith("topn_search:"):
                n_top = int(eff.split(":")[1])
                search_pool = p.deck[:n_top]

            found = next((c for c in search_pool if c["card_id"] == chosen_cid), None)
            self.pending_prompts.pop(0)
            if not found:
                self.rng.shuffle(p.deck)
                return True, "대상 소진"

            p.deck = [c for c in p.deck if c["uid"] != found["uid"]]
            self.rng.shuffle(p.deck)

            if eff in ("deck_search_to_bench_hp70", "deck_search_to_bench_basic"):
                if len(p.bench) < self.max_bench_size(pid):
                    p.bench.append(PokemonSlot(found, entered_turn=self.turn_number))
                    self._log(f"🐾 덱에서 [{CARDS[chosen_cid]['name']}]을(를) 벤치로 내보냈습니다!", "trainer")
                else:
                    p.hand.append(found)
            else:
                p.hand.append(found)
                self._log(f"🔎 덱에서 [{CARDS[chosen_cid]['name']}]을(를) 패로 가져왔습니다.", "trainer")

            self._sync_deck_search_prompts(pid)
            return True, "탐색 완료"

        return False, "처리할 수 없는 선택 응답입니다."

    def _sync_deck_search_prompts(self, pid: int) -> None:
        """Prunes depleted card_ids or full-bench prompts from queued multi-pick deck searches."""
        p = self.players[pid]
        deck_cids = {c["card_id"] for c in p.deck}
        cleaned: List[dict] = []
        for pr in self.pending_prompts:
            if pr.get("pid") == pid and pr.get("type") == "choose_card" and str(pr.get("effect", "")).startswith("deck_search_"):
                if pr["effect"] in ("deck_search_to_bench_hp70", "deck_search_to_bench_basic") and len(p.bench) >= self.max_bench_size(pid):
                    continue
                pr["options"] = [o for o in pr.get("options", []) if o["card_id"] in deck_cids]
                if not pr["options"]:
                    continue
            cleaned.append(pr)
        self.pending_prompts = cleaned

    def _resume_if_turn_waiting(self) -> None:
        if self.pending_prompts or self.phase == "game_over":
            return
        if self.after_promote_next_turn:
            self.after_promote_next_turn = False
            ended = self.after_prompts_end_turn_pid if self.after_prompts_end_turn_pid is not None else self.active_player
            self.after_prompts_end_turn_pid = None
            self.phase = "main"
            self._begin_next_turn(1 - ended)
        elif self.after_prompts_end_turn_pid is not None:
            ended = self.after_prompts_end_turn_pid
            self.after_prompts_end_turn_pid = None
            self._end_of_turn_sequence(ended)

    def _end_game(self, winner_pid: int, reason: str) -> None:
        self.phase = "game_over"
        self.winner = winner_pid
        self.win_reason = reason
        self.pending_prompts = []
        self._log(f"🏆 게임 종료! {reason}", "game_over", {
            "type": "game_over",
            "winner": winner_pid,
            "reason": reason,
        })

    # -------------------------------------------------------------------------
    # Sanitized Player State Serialization
    # -------------------------------------------------------------------------
    def get_state_for_player(self, viewer_pid: int) -> dict:
        me = self.players[viewer_pid]
        opp = self.players[1 - viewer_pid]

        top_prompt = None
        waiting_for_opponent_prompt = False
        if self.pending_prompts:
            if self.pending_prompts[0]["pid"] == viewer_pid:
                raw_prompt = self.pending_prompts[0]
                p_copy = copy.deepcopy({k: v for k, v in raw_prompt.items() if not k.startswith("_") and k != "card_inst"})
                # For deck search prompts, attach remaining deck cards so player can prize-check!
                if p_copy.get("type") == "choose_card":
                    eff_name = str(p_copy.get("effect", ""))
                    if eff_name.startswith("bug_catching_set:"):
                        top_uid_set = set(p_copy.pop("top_uids", []))
                        top_pool = [dc for dc in me.deck if dc["uid"] in top_uid_set]
                        opt_cids = {o["card_id"] for o in p_copy.get("options", [])}
                        p_copy["deck_other_cards"] = self._dedup_card_options(top_pool, lambda cd: cd["id"] not in opt_cids)
                        p_copy["deck_total"] = len(top_pool)
                    elif eff_name != "recon_directive_top2" and not eff_name.startswith("topn_search:"):
                        deck_counts: Dict[str, int] = {}
                        for dc in me.deck:
                            deck_counts[dc["card_id"]] = deck_counts.get(dc["card_id"], 0) + 1
                        opt_cids = set()
                        for opt in p_copy.get("options", []):
                            opt_cids.add(opt["card_id"])
                            opt["count"] = deck_counts.get(opt["card_id"], opt.get("count", 1))
                        cat_order = {"pokemon": 0, "trainer": 1, "energy": 2}
                        other_opts = self._dedup_card_options(me.deck, lambda cd: cd["id"] not in opt_cids)
                        other_opts.sort(
                            key=lambda o: (
                                cat_order.get(CARDS[o["card_id"]]["category"], 3),
                                CARDS[o["card_id"]]["name"],
                            )
                        )
                        p_copy["deck_other_cards"] = other_opts
                        p_copy["deck_total"] = len(me.deck)
                top_prompt = p_copy
            else:
                waiting_for_opponent_prompt = True

        stadium_info = None
        if self.stadium:
            st_c = self.stadium["card"]
            stadium_info = {
                "uid": st_c["uid"],
                "card_id": st_c["card_id"],
                "en_name": CARDS[st_c["card_id"]]["en_name"],
                "owner_pid": self.stadium["owner_pid"],
                "used_by_me": self.stadium["used_turn"].get(viewer_pid) == self.turn_number,
            }

        reveal_opp_board = self.phase not in ("choose_order", "setup")

        return {
            "room_id": self.room_id,
            "viewer_pid": viewer_pid,
            "phase": self.phase,
            "turn_number": self.turn_number,
            "coin_winner": self.coin_winner,
            "first_player": self.first_player,
            "active_player": self.active_player,
            "is_my_turn": (
                self.active_player == viewer_pid
                and self.phase == "main"
                and not self.pending_prompts
            ),
            "winner": self.winner,
            "win_reason": self.win_reason,
            "stadium": stadium_info,
            "turn_flags": {
                "energy_attached": self.energy_attached,
                "supporter_played": self.supporter_played,
                "stadium_played": self.stadium_played,
                "retreated": self.retreated,
                "pluspower_bonus": self.pluspower_bonus,
                "ex_damage_boost": self.ex_damage_boost,
                "briar_active": self.briar_active,
                "item_locked": self.item_lock_until_turn.get(viewer_pid, -1) >= self.turn_number,
            },
            "pending_prompt": top_prompt,
            "waiting_for_opponent_prompt": waiting_for_opponent_prompt,
            "me": {
                "pid": me.pid,
                "name": me.name,
                "setup_ready": me.setup_ready,
                "mulligans": me.mulligans,
                "deck_count": len(me.deck),
                "prize_slots": [c is not None for c in me.prizes],
                "prize_count": self.remaining_prizes_count(viewer_pid),
                "prizes_taken": me.prizes_taken,
                "max_bench": self.max_bench_size(viewer_pid),
                "hand": list(me.hand),
                "discard": list(me.discard),
                "active": me.active.to_dict(self, viewer_pid) if me.active else None,
                "bench": [b.to_dict(self, viewer_pid) for b in me.bench],
            },
            "opponent": {
                "pid": opp.pid,
                "name": opp.name,
                "is_ai": opp.is_ai,
                "setup_ready": opp.setup_ready,
                "mulligans": opp.mulligans,
                "deck_count": len(opp.deck),
                "hand_count": len(opp.hand),
                "prize_slots": [c is not None for c in opp.prizes],
                "prize_count": self.remaining_prizes_count(1 - viewer_pid),
                "prizes_taken": opp.prizes_taken,
                "max_bench": self.max_bench_size(1 - viewer_pid),
                "discard": list(opp.discard),
                "active": opp.active.to_dict(self, 1 - viewer_pid) if (opp.active and reveal_opp_board) else None,
                "bench": [b.to_dict(self, 1 - viewer_pid) for b in opp.bench] if reveal_opp_board else [],
                "opp_bench_setup_count": len(opp.bench) if not reveal_opp_board else 0,
            },
            "logs": self.logs[-45:],
            "last_event": self.last_event,
        }
