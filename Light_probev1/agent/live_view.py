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

    def start(self, tick: int, elixir: float) -> None:
        self.tick, self.elixir = tick, float(elixir)

    def _played(self, cid: int, tick: int, number: int | None = None) -> None:
        """One enemy play. `number` is the game's own play counter (0, 1, 2...): with it the cycle stays
        right even when a play was missed or seen twice. Without it, the play is taken as the next one."""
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
        self.after = {c: self.top - n for c, n in self.num.items()}

    def update(self, raw: dict) -> None:
        tick = int(raw.get("tick") or 0)
        if self.tick is None or tick <= self.tick:
            return
        self.elixir = min(10.0, self.elixir + (tick - self.tick) * TICK_MS * 10.0 / self.bar_ms(tick * TICK_MS))
        self.tick = tick
        for c in raw.get("commands") or ():
            if c.get("kind") != "play" or int(c.get("owner", -1)) != self.side:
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
        for o in raw.get("objects") or ():
            if int(o.get("owner", -1)) != self.side or "tower" in str(o.get("kind") or ""):
                continue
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
                uid = -int(o.get("nativeObjectId") or 0)          # negative: never a play number
                if uid in self.done:
                    continue
                self.done.add(uid)
                if not name_maps.is_card_own_object(name_maps.card_name(cid), o.get("name")):
                    continue
            # a refused card shifts the game's numbers: the same card just counted is the same play
            if tick - self.last.get(cid, -999) >= SAME_PLAY:
                self._played(cid, tick, number)

    def _card(self, cid: int) -> dict:
        return {"card": pretty(name_maps.card_name(cid) or cid), "cost": int(self.costs.get(cid) or 0)}

    def snapshot(self) -> dict:
        # a card comes back in hand once four others were played after it
        return {"elixir": round(self.elixir, 1), "seen": len(self.order),
                "hand": [self._card(c) for c in self.order if self.after[c] >= 4],
                "next": [self._card(c) for c in self.order if self.after[c] < 4]}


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
