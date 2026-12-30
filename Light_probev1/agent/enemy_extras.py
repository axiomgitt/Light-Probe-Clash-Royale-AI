"""Enemy elixir that no card play shows: abilities used, what an Elixir Collector gives, spells gone at once (Zap).

For the models whose own tracker only counts cards (Plan C, cr-rl). Read from the frame of the game.
"""
from __future__ import annotations

from typing import Any

TICK_MS = 50
COLLECTOR_MS = 15_000           # one elixir every 15 s once built, and one more when it goes away (measured)
COLLECTOR_BUILD_TICKS = 20
SPAWN_TICKS = 60
LANDING_TICKS = 20
JOINED_LATE = 200               # first look at a battle after 10 s: what is on the board was paid before
INSTANT = {28000008: "Zap", 28000013: "Clone"}       # on the board for one tick: often seen by no decision


class EnemyExtras:
    def __init__(self, owner: int) -> None:
        from cr_ai.env.opponent_tracker import CollectorWatch

        self.owner = int(owner)
        self._collectors = CollectorWatch(COLLECTOR_MS)
        self.reset()

    def reset(self) -> None:
        self._collectors.reset()
        self._uses: dict[int, int] = {}          # unit -> abilities already counted
        self._casting: set[int] = set()
        self._casters: dict[int, tuple[str, int]] = {}    # unit -> (name, tick last seen)
        self._shown: set[int] = set()            # objects that only an ability makes, already looked at
        self._started = False
        self._landed: dict[int, int] = {}
        self._flying: dict[tuple[int, int], str] = {}     # (tap tick, number) -> spell on its way
        self.instant_spells: list[str] = []               # those that landed since the last call

    def update(self, raw: Any, tick: int) -> tuple[float, int]:
        """(elixir spent on abilities, elixir given by collectors) since the last call."""
        from golemsmash_adapter import ENEMY_ABILITY_META, ENEMY_ABILITY_SPAWN_TO_CASTERS, ST_CASTING, TAG_ABILITY_CASTED, TAG_CASTING_ABILITY
        from live_view import base_card

        self.instant_spells = []
        if not isinstance(raw, dict):
            return 0.0, 0
        for c in raw.get("commands") or ():                # the game stops listing a play when it lands
            if c.get("kind") == "play" and c.get("owner") not in (None, self.owner) and c.get("tapTick"):
                card = base_card(c.get("commandCardId") or c.get("cardId"), INSTANT)
                if card is not None:
                    self._flying[int(c["tapTick"]), int(c.get("playNumber") or 0)] = INSTANT[card]
        for key in [k for k in self._flying if tick >= k[0] + LANDING_TICKS]:
            self.instant_spells.append(self._flying.pop(key))
        charges = {}
        for t in raw.get("abilityTimers") or ():
            if t.get("owner") not in (None, self.owner) and not t.get("estimated") and t.get("remainingCharges") is not None:
                charges.update({int(u): int(t["remainingCharges"]) for u in t.get("objectIds") or ()})
        spent, ages, made = 0.0, {}, []
        for o in raw.get("objects") or ():
            if o.get("owner") in (None, self.owner) or int(o.get("nativeObjectId") or 0) <= 0:
                continue
            uid, name = int(o["nativeObjectId"]), str(o.get("name") or "")
            if name == "ElixirCollector":
                land = self._landed.setdefault(uid, int(o["landTick"]) if (o.get("landTick") or -1) > 0 else tick)
                ages[uid] = max(0, tick - land - COLLECTOR_BUILD_TICKS) * TICK_MS
            if name in ENEMY_ABILITY_SPAWN_TO_CASTERS and uid not in self._shown:
                self._shown.add(uid)
                made.append(name)
            meta = ENEMY_ABILITY_META.get(name)
            if meta is None:
                continue
            self._casters[uid] = (name, tick)
            cost, most = meta
            done, tags = self._uses.get(uid, 0), int(o.get("tags") or 0)
            casting = int(o.get("stateRaw") or 0) == ST_CASTING or bool(tags & TAG_CASTING_ABILITY)
            now = done
            if 0 <= charges.get(uid, -1) <= most:
                now = max(now, most - charges[uid])
            elif casting and uid not in self._casting:
                now += 1
            if tags & TAG_ABILITY_CASTED:
                now = max(now, 1)
            (self._casting.add if casting else self._casting.discard)(uid)
            now = min(now, most)
            spent += (now - done) * float(cost)
            self._uses[uid] = now
        # Its unit can die while casting, or have no readable timer: what the ability puts on the board tells it too
        for name in made:
            near = [(seen, u) for u, (caster, seen) in self._casters.items()
                    if caster in ENEMY_ABILITY_SPAWN_TO_CASTERS[name] and tick - seen <= SPAWN_TICKS]
            if near and not any(self._uses.get(u) for _seen, u in near):
                uid = max(near)[1]
                self._uses[uid] = 1
                spent += float(ENEMY_ABILITY_META[self._casters[uid][0]][0])
        if not self._started and tick >= JOINED_LATE:
            spent = 0.0
        self._started = True
        return spent, self._collectors.update(ages)


class EnemyPlays:
    """Is a new enemy object a new play, the same one again (second unit, second part), or a Mirror?"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._last: dict[str, list[int]] = {}    # card -> [tick last seen, tick played, level]
        self._order: list[tuple[int, str]] = []
        self._mirror_tick = -10_000

    def judge(self, card: str, tick: int, level: int = 0, spell: bool = False) -> str | None:
        """"play", "mirror", or None when it is not a new play."""
        last = self._last.get(card)
        kind: str | None = "play"
        if last is not None:
            seen, played, before = last
            others = {c for t, c in self._order if t >= played and c != card}
            other_level = bool(level and before and level != before)
            if tick - self._mirror_tick < 30 and other_level:
                return None                      # the other units of the Mirror
            if not others and other_level and tick - played >= 8:
                kind = "mirror"
            elif tick - seen < (60 if spell else 30) or tick - played < 200 and len(others) < 3:
                last[0] = tick                   # a card comes back after four others at least
                return None
        if kind == "mirror":
            self._mirror_tick = tick
            self._order.append((tick, "Mirror"))
            return kind
        self._last[card] = [tick, tick, level]
        self._order.append((tick, card))
        return kind


def raw_levels(raw: Any) -> dict[int, int]:
    """Unit -> its level as the game gives it (0 = not read)."""
    return {int(o.get("nativeObjectId") or 0): int(o.get("levelRaw") or 0)
            for o in (raw.get("objects") if isinstance(raw, dict) else None) or ()}
