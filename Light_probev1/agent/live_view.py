"""Live figures for the compact window: clock, crowns, own evolutions and what the enemy has shown.

Display only: nothing here is given to the model. The enemy side is worked out from the cards seen on the
board, as a player would count them, so the window says "estimated".
"""
from __future__ import annotations

import re
from typing import Any

import name_maps

TICK_MS = 50
LANDING = 20            # ticks between a tap and the card landing
SAME_PLAY = 30          # objects of one card within this many ticks are one play
REGULAR_S, OVERTIME_S = 180, 120
CASTING_STATES = (7, 10)          # 7 = ability_underground, 10 = ability_cast
CASTING_TAG_BIT = 1 << 50         # CASTING_ABILITY bit in 64-bit unit tags
# Official Clash Royale cooldowns (ms) for champions whose catalog entry omits cooldown_ms
CHAMPION_COOLDOWN_MS = {
    26000065: 13000,   # Mighty Miner
    26000069: 20000,   # Skeleton King
    26000072: 17000,   # Archer Queen
    26000074: 11000,   # Golden Knight
    26000077: 17000,   # Monk
    26000093: 30000,   # Little Prince
    26000099: 17000,   # Goblinstein
    26000103: 3000,    # Boss Bandit (2 charges, 3s between uses)
}
DEFAULT_ABILITY_COOLDOWN_MS = 15000


def ability_spec_for_object(o: dict, known_costs: Any = None) -> tuple[int, int, int | None] | None:
    """Return (mana_cost, cooldown_ms, max_charges) if `o` is a Champion or Hero with an active ability."""
    raw_cid = o.get("cardId")
    try:
        cid_int = int(raw_cid)
    except (TypeError, ValueError):
        return None
    if cid_int <= 0:
        return None
    name_low = str(o.get("name") or "").lower()
    is_hero = (cid_int // 1_000_000 == 203) or ("hero" in name_low)
    base_cid = base_card(cid_int, known_costs) if known_costs else (
        26_000_000 + (cid_int % 1_000_000) if cid_int // 1_000_000 in (13, 203) else cid_int
    )
    if base_cid is None:
        base_cid = cid_int
    try:
        import unit_tables
        info = unit_tables.card_info(base_cid)
    except Exception:
        info = {}
    if not info:
        if base_cid in CHAMPION_COOLDOWN_MS:
            return (1, CHAMPION_COOLDOWN_MS[base_cid], None)
        return None
    if is_hero and info.get("hero_active_ability"):
        cost = int(info.get("hero_ability_mana_cost") or 1)
        cd = int(info.get("hero_ability_cooldown_ms") or DEFAULT_ABILITY_COOLDOWN_MS)
        charges = info.get("hero_ability_max_charges")
        return (cost, cd, int(charges) if charges is not None else None)
    if info.get("active_ability"):
        cost = int(info.get("active_ability_mana_cost") or 1)
        cd = int(info.get("active_ability_cooldown_ms") or CHAMPION_COOLDOWN_MS.get(base_cid, DEFAULT_ABILITY_COOLDOWN_MS))
        # Classic champions (Archer Queen, Golden Knight, Skeleton King, Monk, Mighty Miner, Little Prince)
        # can reuse their ability after cooldown; only multi-charge capped champions like Boss Bandit (2) have a hard cap.
        charges = info.get("active_ability_max_charges")
        hard_charges = int(charges) if (charges is not None and int(charges) > 1) else None
        return (cost, cd, hard_charges)
    return None


def ability_price(unit: Any) -> int:
    try:
        from golemsmash_adapter import ENEMY_ABILITY_META
        return int(ENEMY_ABILITY_META[str(unit)][0])
    except (ImportError, KeyError):
        return 1


# Game files use other names than the cards do.
NAMES = {
    "Archer": "Archers", "Pekka": "P.E.K.K.A", "MiniPekka": "Mini P.E.K.K.A", "SkeletonWarriors": "Guards",
    "IceSpirits": "Ice Spirit", "FireSpirits": "Fire Spirit", "ZapMachine": "Sparky", "RageBarbarian": "Lumberjack",
    "IceGolemite": "Ice Golem", "BlowdartGoblin": "Dart Goblin", "AngryBarbarians": "Elite Barbarians",
    "AxeMan": "Executioner", "Assassin": "Bandit", "DarkWitch": "Night Witch", "Ghost": "Royal Ghost",
    "MiniSparkys": "Zappies", "MovingCannon": "Cannon Cart", "SkeletonBalloon": "Skeleton Barrel",
    "DartBarrell": "Flying Machine", "Wallbreakers": "Wall Breakers", "EliteArcher": "Magic Archer",
    "WitchMother": "Mother Witch", "GiantBuffer": "Rune Giant", "Xbow": "X-Bow", "FirespiritHut": "Furnace",
    "Log": "The Log", "BarbLog": "Barbarian Barrel", "Heal": "Heal Spirit", "Snowball": "Giant Snowball",
}


def pretty(name: Any) -> str:
    """Card name as players know it: IceSpirits -> Ice Spirit, HogRider -> Hog Rider."""
    s = str(name or "")
    return NAMES.get(s) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s).replace("_", " ")


def base_card(card_id: Any, known: Any) -> int | None:
    """Card id without its form: an evolved unit carries 13xxxxxx, a hero 203xxxxxx."""
    try:
        cid = int(card_id)
    except (TypeError, ValueError):
        return None
    if cid in known:
        return cid
    if name_maps.EVOLVED_BUILDINGS.get(cid) in known:
        return name_maps.EVOLVED_BUILDINGS[cid]
    if cid // 1_000_000 in (13, 203):
        same = [c for c in (family * 1_000_000 + cid % 1_000_000 for family in (26, 27, 28)) if c in known]
        return same[0] if same else None
    return None


def clock(tick: int) -> tuple[int, bool]:
    """Seconds left on the game's clock, and whether this is overtime."""
    spent = max(0, tick) * TICK_MS // 1000
    if spent < REGULAR_S:
        return REGULAR_S - spent, False
    return max(0, REGULAR_S + OVERTIME_S - spent), True


class EnemyView:
    """Enemy elixir, hand and card order, from the cards that landed."""

    def __init__(self, side: int, costs: dict[int, float], bar_ms: Any) -> None:
        self.side, self.costs, self.bar_ms = side, costs, bar_ms
        self.tick: int | None = None
        self.elixir = 0.0
        self.order: list[int] = []            # cards seen, the last played at the end
        self.after: dict[int, int] = {}       # plays since each card was last played
        self.done: set[int] = set()           # play numbers already counted
        self.coming: dict[int, tuple[int, int]] = {}
        self.last: dict[int, int] = {}
        self.log: list[tuple[int, int]] = []  # (tick, card) of the last plays, for the play feed
        self.num: dict[int, int] = {}         # card -> the game's number of its last play
        self.top = -1                         # the highest play number so far
        self._play_history: list[int] = []
        self._cycle_tracker = None
        self._timed: set[int] | None = None     # the enemy heroes, when the game gives their timer
        self.abilities: dict[int, dict[str, Any]] = {}  # live enemy champion/hero ability cooldown tracker

    def start(self, tick: int, elixir: float) -> None:
        self.tick, self.elixir = tick, float(elixir)

    def _played(self, cid: int, tick: int, number: int | None = None) -> None:
        """One enemy play. `number` is the game's own play counter (0, 1, 2...): with it a play seen twice counts
        once and the order stays right. Without it, the play is taken as the next one."""
        if number is None:
            number = self.top + 1
        if number <= self.top and self.num.get(cid) == number:
            return                            # the same play, seen again
        self.top = max(self.top, number)
        self.log = (self.log + [(tick, cid)])[-8:]
        self.elixir = max(0.0, self.elixir - float(self.costs.get(cid) or 0.0))
        self.last[cid] = tick
        if cid not in self.num and len(self.num) >= 8:
            return                            # a ninth card: a copy (Mirror) or a spawn, not the deck
        if number >= self.num.get(cid, -1):
            self.num[cid] = number
        self.order = sorted(self.num, key=self.num.get)
        self._play_history.append(cid)
        # The plays seen since each card's last one. The game's numbers skip one when it refuses a card, mostly on Null's.
        self.after = {c: self._play_history[::-1].index(c) for c in self.num}
        if self._cycle_tracker is not None:
            self._cycle_tracker.observe(cid)
        elif len(self.order) == 8:
            try:
                import cycle_intel
                tr = cycle_intel.CycleTracker(list(self.order))
                for past_cid in self._play_history:
                    tr.observe(past_cid)
                self._cycle_tracker = tr
            except Exception:
                self._cycle_tracker = None

    def update(self, raw: dict) -> None:
        tick = int(raw.get("tick") or 0)
        if self.tick is None or tick <= self.tick:
            return
        self.elixir = min(10.0, self.elixir + (tick - self.tick) * TICK_MS * 10.0 / self.bar_ms(tick * TICK_MS))
        self.tick = tick
        for c in raw.get("commands") or ():
            if int(c.get("owner", -1)) != self.side:
                continue
            if c.get("kind") == "ability":
                src = int(c.get("sourceObjectId") or 0)
                ab = self.abilities.get(src)
                if ab is not None and tick - int(ab.get("last_cast_tick", -999)) >= 20:
                    ab["last_cast_tick"] = tick
                    ab["used_count"] = int(ab.get("used_count", 0)) + 1
                    self.elixir = max(0.0, self.elixir - float(ab.get("cost") or 0.0))
                continue
            if c.get("kind") != "play":
                continue
            number = int(c.get("playNumber") or 0) - 1
            cid = base_card(c.get("commandCardId"), self.costs) or base_card(c.get("cardId"), self.costs)
            if cid and number not in self.done:
                self.coming[number] = (int(c.get("tapTick") or 0) + LANDING, cid)
        for number, (landing, cid) in sorted(self.coming.items()):
            if tick >= landing:               # shown only once it is on the board
                del self.coming[number]
                self.done.add(number)
                self._played(cid, tick, number)
        timers = [t for t in raw.get("abilityTimers") or () if int(t.get("owner", -1)) == self.side]
        self._timed = None if raw.get("abilityTimers") is None or any(t.get("estimated") for t in timers) else {
            int(u) for t in timers for u in t.get("objectIds") or ()}
        alive_enemy_uids: set[int] = set()
        for o in raw.get("objects") or ():
            if int(o.get("owner", -1)) != self.side or "tower" in str(o.get("kind") or ""):
                continue
            uid_pos = int(o.get("nativeObjectId") or 0)
            if uid_pos > 0:
                alive_enemy_uids.add(uid_pos)
                self._track_ability(o, uid_pos, tick)
            cid = base_card(o.get("cardId"), self.costs)
            if cid is None:
                continue
            number = None
            if "landTick" in o:
                number = int(o.get("secondaryIndex", -1))
                if number < 0 or int(o.get("landTick") or 0) <= 0 or number in self.done or number in self.coming:
                    continue
                self.done.add(number)
            else:
                uid = -uid_pos                # negative: never a play number
                if uid in self.done:
                    continue
                self.done.add(uid)
                if not name_maps.is_card_own_object(name_maps.card_name(cid), o.get("name")):
                    continue
            # a refused card shifts the game's numbers: the same card just counted is the same play
            if tick - self.last.get(cid, -999) >= SAME_PLAY:
                self._played(cid, tick, number)
        # Retire les champions/heros adverses morts du suivi de recharge
        for dead_uid in [u for u in self.abilities if u not in alive_enemy_uids]:
            del self.abilities[dead_uid]
        # Si la sonde (root ou rootless RAM) fournit l'elixir adverse exact et les abilityTimers exacts,
        # on les utilise en priorite pour la fenetre live.
        for pl in raw.get("players") or ():
            if int(pl.get("owner", -1)) == self.side and pl.get("elixirRaw") is not None:
                try:
                    self.elixir = max(0.0, min(10.0, float(pl["elixirRaw"]) / 10000.0))
                except (TypeError, ValueError):
                    pass
                break
        for tm in raw.get("abilityTimers") or ():
            if int(tm.get("owner", -1)) != self.side or tm.get("estimated"):
                continue
            rem_ms = max(0, int(tm.get("remainingCooldownMs") or 0))
            rem_ch = tm.get("remainingCharges")
            for u in tm.get("objectIds") or ():
                ab = self.abilities.get(int(u))
                if ab is not None:
                    ab["ram_cooldown_ms"] = rem_ms
                    if rem_ch is not None and int(rem_ch) >= 0:
                        ab["ram_charges_left"] = int(rem_ch)

    def _track_ability(self, o: dict, uid: int, tick: int) -> None:
        """Estime la recharge du pouvoir d'un heros/champion adverse depuis le moment ou on le voit l'utiliser."""
        if o.get("hp") is not None and int(o.get("hp") or 0) <= 0:
            self.abilities.pop(uid, None)
            return
        ab = self.abilities.get(uid)
        if ab is None:
            # Its shots, its skeletons and its effects carry the hero's card too: only the hero itself has the ability.
            if self._timed is not None:
                hero = uid in self._timed
            else:
                card = name_maps.card_name(base_card(o.get("cardId"), self.costs))
                hero = o.get("kind") != "projectile" and name_maps.is_card_own_object(card, o.get("name"), o.get("kind"))
            if not hero:
                return
            spec = ability_spec_for_object(o, self.costs)
            if spec is None and self._timed:  # a hero our tables do not have: the game itself says it has an ability
                spec = (ability_price(o.get("name")), DEFAULT_ABILITY_COOLDOWN_MS, None)
            if spec is None:
                return
            cost, cd_ms, max_charges = spec
            ab = {
                "id": uid,
                "unit": pretty(o.get("name") or name_maps.card_name(o.get("cardId")) or "Hero"),
                "cost": cost,
                "cooldown_ms": cd_ms,
                "max_charges": max_charges,
                "used_count": 0,
                "last_cast_tick": -9999,
                "casting_now": False,
            }
            self.abilities[uid] = ab
        state_raw = int(o.get("stateRaw") or 0)
        tags = int(o.get("tags") or 0)
        casting = (state_raw in CASTING_STATES) or bool(tags & CASTING_TAG_BIT)
        if casting and not ab["casting_now"] and (tick - int(ab["last_cast_tick"])) >= 20:
            ab["last_cast_tick"] = tick
            ab["used_count"] = int(ab["used_count"]) + 1
            self.elixir = max(0.0, self.elixir - float(ab["cost"]))
        ab["casting_now"] = casting

    def ability_states(self) -> list[dict]:
        """Etat estime de chaque pouvoir de heros/champion adverse vivant sur le plateau."""
        tick = int(self.tick or 0)
        out: list[dict] = []
        for ab in self.abilities.values():
            max_ch = ab["max_charges"]
            used = int(ab["used_count"])
            charges_left = ab.get("ram_charges_left") if "ram_charges_left" in ab else (
                None if max_ch is None else max(0, max_ch - used)
            )
            if "ram_cooldown_ms" in ab:
                rem_ms = int(ab["ram_cooldown_ms"])
            elif ab["last_cast_tick"] < 0:
                rem_ms = 0
            else:
                elapsed_ms = max(0, tick - int(ab["last_cast_tick"])) * TICK_MS
                rem_ms = max(0, int(ab["cooldown_ms"]) - elapsed_ms)
            ready = (rem_ms == 0) and (charges_left is None or charges_left > 0)
            out.append({
                "id": ab["id"],
                "unit": ab["unit"],
                "cost": ab["cost"],
                "ready": ready,
                "cooldown_ms": rem_ms,
                "cooldown_s": round(rem_ms / 1000.0, 1),
                "charges_left": charges_left,
            })
        return out

    def _card(self, cid: int) -> dict:
        return {"card": pretty(name_maps.card_name(cid) or cid), "cost": int(self.costs.get(cid) or 0)}

    def snapshot(self) -> dict:
        # a card comes back in hand once four others were played after it
        out = {"elixir": round(self.elixir, 1), "seen": len(self.order),
               "hand": [self._card(c) for c in self.order if self.after[c] >= 4],
               "next": [self._card(c) for c in self.order if self.after[c] < 4],
               "abilities": self.ability_states()}
        if self._cycle_tracker is not None:
            probs, certain = self._cycle_tracker.hand_probabilities()
            nxt_cid, nxt_p, nxt_ok = self._cycle_tracker.next_card_probability()
            out["exact_hand"] = [
                {**self._card(c), "prob": round(p * 100)} for c, p in probs
            ]
            out["exact_certain"] = certain
            if nxt_cid is not None:
                out["exact_next"] = {**self._card(nxt_cid), "prob": round(nxt_p * 100), "certain": nxt_ok}
        return out


class LiveView:
    def __init__(self, owner: int, specs: dict, bar_ms: Any) -> None:
        self.owner = owner
        self.specs = specs
        self.evo: list[dict] = []
        self.cycle: dict[int, int] = {}       # own evolved cards: plays since the last evolved one
        self.taps: set[int] = set()
        costs = {int(c): float(getattr(s, "elixir_cost", 0) or 0) for c, s in specs.items()}
        self.enemy = EnemyView(1 - owner, costs, bar_ms)
        self.mine = EnemyView(owner, costs, bar_ms)   # our own plays, counted the same way, for the feed

    def update(self, raw: dict) -> None:
        self.enemy.update(raw)
        if self.mine.tick is None:
            self.mine.start(int(raw.get("tick") or 0), 0.0)
        self.mine.update(raw)
        for c in raw.get("commands") or ():
            tap = int(c.get("tapTick") or 0)
            if c.get("kind") != "play" or int(c.get("owner", -1)) != self.owner or tap in self.taps:
                continue
            self.taps.add(tap)
            cid, param = base_card(c.get("commandCardId") or c.get("cardId"), self.specs), int(c.get("cardParameter") or 0)
            if cid is not None:               # bit 0: evolved play; bits 7-10: plays in this cycle
                self.cycle[cid] = 0 if param & 1 else ((param >> 7) & 15) or self.cycle.get(cid, 0) + 1

    def _counted(self, raw: dict) -> list[dict]:
        """Evolutions counted from our own plays, for a game version whose counter the reader cannot find."""
        me = next((p for p in raw.get("players") or () if int(p.get("owner", -1)) == self.owner), {})
        out = []
        for d in me.get("deck") or ():
            cid = base_card(d.get("cardId"), self.specs)
            need = int(getattr(getattr(self.specs.get(cid), "evolution", None), "cycle_required", 0) or 0)
            if int(d.get("cardParameter") or 0) & 1 and need:
                out.append({"card": pretty(name_maps.card_name(cid)), "need": need,
                            "done": min(need, self.cycle.get(cid, 0))})
        return out

    def _evolutions(self, raw: dict, obs: Any) -> list[dict]:
        me = next((p for p in obs.players if int(p.owner) == self.owner), None)
        out = []
        for st in getattr(me, "evolution_runtime_states", ()) or ():
            cid, done = getattr(st, "card_id", None), getattr(st, "deployments_in_cycle", None)
            need = int(getattr(st, "cycle_required", 0) or 0)
            if cid is None or done is None or not need:
                continue
            ready = bool(getattr(st, "ready", False))
            out.append({"card": pretty(name_maps.card_name(cid)), "need": need,
                        "done": need if ready else min(int(done), need - 1)})
        self.evo = out or self.evo            # light readings do not carry them: keep the last known
        return self.evo or self._counted(raw)

    def towers(self, raw: dict) -> dict:
        """Health left (0 to 1) of each tower as the player sees the arena: [left, king, right]; 0 once down."""
        out = {"me": [0.0, 0.0, 0.0], "foe": [0.0, 0.0, 0.0]}
        for o in raw.get("objects") or ():
            kind = str(o.get("kind") or "")
            if not kind.startswith("tower"):
                continue
            side = "me" if int(o.get("owner", -1)) == self.owner else "foe"
            x = float(o.get("x") or 9000)
            left = x < 9000 if self.owner == 0 else x > 9000          # the arena is turned for the top player
            slot = 1 if "king" in kind else (0 if left else 2)
            hp, top = float(o.get("hp") or 0), float(o.get("maxHp") or 0)
            out[side][slot] = round(max(0.0, min(1.0, hp / top)), 3) if top > 0 else 0.0
        return out

    def feed(self) -> list[dict]:
        """The last plays of both sides, newest first."""
        plays = [(t, True, c) for t, c in self.mine.log] + [(t, False, c) for t, c in self.enemy.log]
        out = []
        for t, mine, cid in sorted(plays, key=lambda p: -p[0])[:6]:
            left, overtime = clock(t)
            out.append(dict(self.enemy._card(cid), me=mine, at=f"{left // 60}:{left % 60:02d}", ot=overtime))
        return out

    def snapshot(self, raw: dict, obs: Any, latency_ms: float) -> dict:
        left, overtime = clock(int(raw.get("tick") or 0))
        crowns = list(raw.get("crownsRaw") or (0, 0))
        return {"left": left, "overtime": overtime, "crowns": [int(crowns[self.owner]), int(crowns[1 - self.owner])],
                "ms": int(round(latency_ms)), "evo": self._evolutions(raw, obs), "enemy": self.enemy.snapshot(),
                "towers": self.towers(raw), "feed": self.feed()}


def decoded_units(raw: dict) -> list[dict]:
    """Retourne les objets de `raw` enrichis par `unit_tables` (tags 64 bits, stateName, tableName)."""
    try:
        import unit_tables
    except Exception:
        return list(raw.get("objects") or ())
    return [unit_tables.enrich_object(o) for o in (raw.get("objects") or ())]
