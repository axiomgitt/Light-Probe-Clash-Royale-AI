"""What a FirstLight V4 model must see, exactly as in its training (native_runner/battle_env.py).

The bridge builds one observation for every model. Three things in it differed from what a V4 model was trained
on; V4View puts them right just before the model decides, and nothing else (masks, touches, other models) changes:

  * the elixir speed: training gives x1 / x2 / x3, the bridge always said x1;
  * the cards each side has played: training sends one event per card played, and the model's own tracker builds
    the opponent's elixir, cycle and evolutions from them. The bridge never sent any: the model played with an
    empty opponent, "between 0 and 10 elixir", for the whole battle;
  * a destroyed tower: training keeps it in the list, marked destroyed; in the live game it simply disappears.

The missing events and the towers were found by replaying recorded battles.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from typing import Any

PRINCESS_SPOTS = (("princess_left", 3500.0), ("princess_right", 14500.0))
PRINCESS_Y = {0: 6500.0, 1: 25500.0}


@lru_cache(maxsize=1)
def _timeline():
    from native_runner.battle_env import STANDARD_GAME_MODE
    from native_runner.timeline import load_game_mode_timeline
    return load_game_mode_timeline(STANDARD_GAME_MODE).timeline


def elixir_multiplier(tick: int) -> float:
    """x1 / x2 / x3 from the game's own timeline, the one used in training."""
    return float(_timeline().phase(int(tick))[1])


class V4View:
    MIRROR = 28_000_006
    LANDING_TICKS = 21                # measured: the elixir is spent and the unit appears 21 ticks after the touch
    EVENT_WINDOW = 40
    # A card played goes to the back of the deck. Of 1,454 enemy plays read from the board alone, 51 were not plays
    # (a Skeleton Barrel that bursts, a Skeleton King's skeletons...); asking for 3 other cards first leaves 1.
    OTHERS_BEFORE_REPEAT = 3

    def __init__(self, owner: int, card_specs: Any, own_deck=(), enemy_deck=()) -> None:
        from tick_recorder import BoardPlays
        self.owner, self.card_specs = int(owner), card_specs
        self.decks = {self.owner: {int(c) for c in own_deck}, 1 - self.owner: {int(c) for c in enemy_deck}}
        self.revealed: dict[int, set[int]] = {0: set(), 1: set()}
        self.princess_hp: dict[tuple[int, str], tuple[int, float]] = {}     # (side, kind) -> entity id, max HP
        self.board = BoardPlays()                 # the plays seen on the board, for a reader that has no enemy taps
        self._board_read = 0
        self._tapped: set[int] = set()            # sides whose taps the reader gives
        self._taps: dict[tuple, dict | None] = {}       # touches waiting for their card to land (None: done)
        self._new: list[dict] = []                # played, not given to the model yet
        self._events: list[Any] = []
        self._last_tick = 0
        self._order: dict[int, list[int]] = {0: [], 1: []}      # cards played, in order

    def _base(self, card_id: Any) -> int | None:
        from live_view import base_card             # an evolved unit or a hero is the same card of the deck
        cid = base_card(card_id, self.card_specs)
        return cid if cid is not None and 26_000_000 <= cid < 29_000_000 else None

    # ------------------------------------------------------------------ cards played
    def update(self, raw: dict) -> None:
        """Notes every card that has landed since the last reading, for both sides."""
        tick = int(raw.get("tick") or 0)
        for c in raw.get("commands") or ():
            side, tap = c.get("owner"), c.get("tapTick")
            if c.get("kind") != "play" or side not in (0, 1) or tap is None:
                continue
            self._tapped.add(side)
            self._taps.setdefault((side, int(tap), c.get("cardId"), c.get("playNumber")), c)
        # The game drops a touch from its list as the card lands, so it is kept here; until then the opponent's
        # touch is not public, and the model must not know about it.
        for key, c in sorted(self._taps.items(), key=lambda kv: kv[0][1]):
            if c is None or key[1] + self.LANDING_TICKS > tick:
                continue
            self._taps[key] = None
            self._note(key[0], c.get("deckCardId") or c.get("cardId"), c.get("cardId"), key[1] + self.LANDING_TICKS,
                       int(c.get("cardParameter") or 0) & 0xF == 1, (c.get("x"), c.get("y")))
        self.board.add(raw)
        found, self._board_read = self.board.plays[self._board_read:], len(self.board.plays)
        for p in found:
            if p["owner"] in self._tapped or p["cardId"] in self._order[p["owner"]][-self.OTHERS_BEFORE_REPEAT:]:
                continue
            evolved = any(o.get("owner") == p["owner"] and int(o.get("cardId") or 0) // 1_000_000 == 13
                          and self._base(o.get("cardId")) == p["cardId"] for o in raw.get("objects") or ())
            self._note(p["owner"], p["cardId"], p["cardId"], int(p["landTick"]), evolved, (p["x"], p["y"]))

    def _note(self, side: int, deck_card: Any, card: Any, tick: int, evolved: bool, spot: tuple) -> None:
        visible, effective = self._base(deck_card), self._base(card)
        known = self.revealed[side]
        if effective == self.MIRROR:              # an enemy Mirror comes without the card it copies: the last one played
            visible, effective = self.MIRROR, next((c for c in reversed(self._order[side]) if c != self.MIRROR), None)
        if visible is None or (self.decks[side] and visible not in self.decks[side]):
            return
        if visible == self.MIRROR and (effective in (None, self.MIRROR) or effective not in known):
            return                                # the copied card is not known: its price would be a guess
        if visible not in known and len(known) >= 8:
            return                                # a deck has 8 cards: this one is a misread
        known.add(visible)
        self._order[side].append(visible)
        self._new.append({"side": side, "card": visible, "effective": effective or visible, "tick": tick,
                          "form": int(evolved), "spot": spot})

    def _play_events(self, now: int) -> tuple:
        """One "action_executed" event per card, as in training. Never dated before the model's last look: its
        tracker drops what is older."""
        from native_runner.contracts import EventV1
        for p in self._new:
            mirror = p["card"] == self.MIRROR
            cost = float(self.card_specs[p["effective"]].elixir_cost or 0) + (1.0 if mirror else 0.0)
            x, y = p["spot"]
            self._events.append(EventV1(
                tick=min(now, max(p["tick"], self._last_tick)), event_type="action_executed", owner=p["side"],
                card_id=p["card"], position=(float(x), float(y)) if x is not None and y is not None else None,
                data={"kind": "play_card", "action_id": f"live-{p['side']}-{p['tick']}-{p['card']}",
                      "visible_card_id": p["card"], "effective_card_id": p["effective"], "effective_cost": cost,
                      "form_code": p["form"]}))
        self._new.clear()
        self._last_tick = now
        self._events = [e for e in self._events if e.tick >= now - self.EVENT_WINDOW]
        return tuple(self._events)

    def enemy_start_elixir(self, tick: int, mine: float) -> float:
        """Both sides start with the same elixir. A battle joined later: the most it can be."""
        return mine if tick <= 160 and not self.revealed[self.owner] and not self.revealed[1 - self.owner] else 10.0

    def _towers(self, obs: Any) -> tuple:
        from native_runner.contracts import TowerStateV1
        out, here = [], set()
        for t in obs.towers:
            here.add((int(t.owner), t.tower_kind))
            if t.tower_kind != "king":
                self.princess_hp[(int(t.owner), t.tower_kind)] = (int(t.entity_id), float(t.max_hitpoints))
            alive = float(t.hitpoints) > 0
            out.append(t if t.active == alive else replace(t, active=alive))
        crowns = {int(p.owner): int(p.crowns) for p in obs.players}
        for side in (0, 1):
            missing = [(k, x) for k, x in PRINCESS_SPOTS if (side, k) not in here]
            # The other side's crowns must account for it: a tower the reader merely misses is not a dead one.
            if not missing or crowns.get(1 - side, 0) < len(missing):
                continue
            sibling = next((hp for (s, _), (_, hp) in self.princess_hp.items() if s == side), 1.0)
            for kind, x in missing:
                eid, max_hp = self.princess_hp.get((side, kind), (990_000_000 + side * 2 + (x > 9000), sibling))
                out.append(TowerStateV1(entity_id=eid, owner=side, tower_kind=kind, position=(x, PRINCESS_Y[side]),
                                        hitpoints=0.0, max_hitpoints=max_hp, active=False,
                                        tower_troop_id=next((t.tower_troop_id for t in obs.towers if int(t.owner) == side
                                                             and t.tower_kind != "king"), 159_000_000)))
        return tuple(out[:6])

    def apply(self, obs: Any) -> Any:
        return replace(
            obs,
            time=replace(obs.time, elixir_multiplier=elixir_multiplier(obs.tick)),
            players=tuple(replace(p, revealed_cards=tuple(sorted(self.revealed[int(p.owner)]))) for p in obs.players),
            towers=self._towers(obs),
            events=tuple(obs.events) + self._play_events(int(obs.tick)))
