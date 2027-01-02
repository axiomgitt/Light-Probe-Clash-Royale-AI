"""Emotes: when to send which emote, from what happens in the match.

Only polite modes (no spam, no mocking phrase):

    nice_low      2-3 a match   goblin kiss only
    nice_medium   ~10 a match   goblin kiss + Good luck / Well played / Wow / Thanks / Good game

    random        ~10 a match   the 8 pictures on the first page of the player's own menu, drawn at random

    match state -> events -> rules table -> safety veto -> one emote key (or nothing)

Pure logic, no I/O: light_bridge.py feeds a StepState every decision step and taps the key that comes back.
Plays always win: no emote while a card play is likely, in flight or just sent, or while our towers are
under attack (the emote menu covers the hand), so busy matches end below the target.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

# Screen positions measured on 900x2000 (Null's Royale 16.635): 8 emotes in two rows over the arena,
# 6 quick-chat phrases where the hand is. Only the ones a polite mode can send are needed.
POINTS_900x2000 = {
    "goblin_kiss": (396, 1606),
    "good_luck": (267, 1793), "well_played": (535, 1793), "wow": (774, 1793),
    "thanks": (267, 1880), "good_game": (535, 1880),
}
# The 8 pictures of the first page (Clash Royale 17.456). What they show is the player's choice, in the game.
PICTURES = tuple(f"picture_{n}" for n in range(1, 9))
POINTS_900x2000.update({f"picture_{n + 1}": ((233, 393, 551, 710)[n % 4], (1445, 1606)[n // 4]) for n in range(8)})
DEFAULT_BUTTON = "86,1770"        # the speech-bubble button with the menu closed, on 900x2000
MENU_OPEN_S = 0.22                # menu slide-in before the emote can be tapped

# "goblin_kiss" is a place in the menu (2nd row, 2nd emote): the goblin kiss by default, else what the player put there.
LABEL = {"goblin_kiss": "your emote (2nd row, 2nd)", "good_luck": "Good luck!", "well_played": "Well played!", "wow": "Wow!",
         "thanks": "Thanks!", "good_game": "Good game!"}
FRIENDLY = ("goblin_kiss", "good_luck", "well_played", "wow", "thanks", "good_game")
LABEL.update({k: f"picture {k[-1]} of your menu" for k in PICTURES})
ALL = FRIENDLY + PICTURES


@dataclass(frozen=True)
class Mode:
    target: tuple[int, int]      # emotes per match (min, max): one value is drawn per match
    allowed: tuple[str, ...]
    min_gap_s: float             # never two emotes closer than this
    filler: bool                 # emote between events too, to reach the target


MODES = {
    "nice_low": Mode((2, 3), ("goblin_kiss",), 25.0, True),
    "nice_medium": Mode((9, 11), FRIENDLY, 9.0, True),
    "random": Mode((9, 11), PICTURES, 9.0, True),
}
MODE_NAMES = ("off",) + tuple(MODES)

# event -> (chance, {emote: weight})
RULES: dict[str, tuple[float, dict[str, int]]] = {
    "match_start":        (0.90, {"good_luck": 70, "goblin_kiss": 30}),
    "took_tower":         (0.35, {"thanks": 50, "goblin_kiss": 50}),
    "took_last_tower":    (0.60, {"good_game": 60, "goblin_kiss": 40}),
    "lost_tower":         (0.70, {"well_played": 70, "goblin_kiss": 30}),
    "our_tower_low":      (0.20, {"wow": 100}),
    "big_defense":        (0.35, {"wow": 50, "goblin_kiss": 50}),
    "push_damage":        (0.15, {"goblin_kiss": 100}),
    "double_elixir":      (0.10, {"goblin_kiss": 100}),
    "overtime":           (0.35, {"wow": 60, "goblin_kiss": 40}),
    "final_seconds_lead": (0.80, {"good_game": 70, "goblin_kiss": 30}),
    "final_seconds_down": (0.80, {"well_played": 60, "good_game": 40}),
    "comeback":           (0.40, {"wow": 60, "goblin_kiss": 40}),
}
# nice_low: 2-3 kisses a match, at the start, a lost tower and the final seconds
LOW_CHANCE = {"match_start": 0.9, "lost_tower": 0.6, "final_seconds_lead": 0.8, "final_seconds_down": 0.8,
              "took_last_tower": 0.5}
FILLER: dict[str, dict[str, int]] = {
    "winning_big": {"goblin_kiss": 60, "thanks": 40},
    "winning":     {"goblin_kiss": 60, "wow": 40},
    "even":        {"goblin_kiss": 50, "wow": 30, "good_luck": 20},
    "losing":      {"goblin_kiss": 50, "well_played": 50},
    "losing_big":  {"well_played": 60, "goblin_kiss": 40},
}
# Events worth an emote even when the match has had its share.
PRIORITY = {"match_start", "took_tower", "took_last_tower", "lost_tower", "final_seconds_lead",
            "final_seconds_down", "comeback"}

MATCH_S = 180.0          # regulation; overtime extends the pacing window
OVERTIME_S = 120.0


@dataclass
class StepState:
    t_s: float                         # seconds since the battle started
    crowns_me: int = 0
    crowns_foe: int = 0
    my_hp: dict[str, float] = field(default_factory=dict)    # tower key (king/left/right) -> HP
    foe_hp: dict[str, float] = field(default_factory=dict)
    threats_near: int = 0              # enemy troops near our towers
    act_prob: float = 0.0              # the model's "play now" probability
    pending_plays: int = 0
    since_play_s: float = 99.0         # seconds since our last card play
    in_overtime: bool = False


class EmoteEngine:
    def __init__(self, mode: str, rng: random.Random | None = None) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown emote mode: {mode}")
        self.mode_name, self.mode = mode, MODES[mode]
        self.rng = rng or random.Random()
        self.target = self.rng.randint(*self.mode.target)
        self.sent: list[tuple[float, str]] = []
        self.queue: list[tuple[float, str]] = []      # events waiting for a safe moment: (t seen, event)
        self.prev: StepState | None = None
        self.max_my_hp: dict[str, float] = {}
        self.max_foe_hp: dict[str, float] = {}
        self.low_flagged: set[str] = set()
        self.recent_foe_damage: list[tuple[float, float]] = []
        self.threat_peak = 0
        self.threat_hp_start = 0.0
        self.flags: set[str] = set()
        self.worst_diff = 0
        self.last_reason = ""
        self.bag: list[str] = []              # random mode: every picture comes up once before one comes back
        self.steps = self.safe_steps = 0      # how often it was safe to emote this match (for pacing)

    # ---------------------------------------------------------------- public
    def step(self, s: StepState) -> str | None:
        """Call once per decision step. Returns the emote to send now, or None."""
        for ev in self._events(s):
            self.queue.append((s.t_s, ev))
        self.queue = [(t, ev) for t, ev in self.queue if s.t_s - t <= 6.0]   # stale reactions are dropped
        self.prev = s
        self.steps += 1
        if not self._safe(s):
            return None
        self.safe_steps += 1
        if len(self.sent) >= self.target and not any(ev in PRIORITY for _, ev in self.queue):
            return None
        if self.sent and s.t_s - self.sent[-1][0] < self.mode.min_gap_s:
            return None
        if len(self.sent) >= self.target + max(1, round(self.target * 0.1)):
            return None                              # hard cap, priority events included
        while self.queue:
            _, ev = self.queue.pop(0)
            choice = self._react(ev)
            if choice:
                return self._send(s, choice, ev)
        if self.mode.filler and self._filler_due(s):
            choice = self._pick(FILLER[self._match_state(s)])
            if choice:
                return self._send(s, choice, "filler")
        return None

    @property
    def count(self) -> int:
        return len(self.sent)

    # ---------------------------------------------------------------- events
    def _events(self, s: StepState) -> list[str]:
        ev: list[str] = []
        p = self.prev
        for k, hp in s.my_hp.items():
            self.max_my_hp[k] = max(self.max_my_hp.get(k, 0.0), hp)
        for k, hp in s.foe_hp.items():
            self.max_foe_hp[k] = max(self.max_foe_hp.get(k, 0.0), hp)
        if p is None:
            if s.t_s < 15:
                ev.append("match_start")
            return ev
        if s.crowns_me > p.crowns_me:
            ev.append("took_last_tower" if s.crowns_me >= 2 else "took_tower")
        if s.crowns_foe > p.crowns_foe:
            ev.append("lost_tower")
        for k, hp in s.my_hp.items():
            key = f"me:{k}"
            if hp > 0 and self.max_my_hp.get(k) and hp / self.max_my_hp[k] < 0.15 and key not in self.low_flagged:
                self.low_flagged.add(key)
                ev.append("our_tower_low")
        # our push dealing damage: 25% of a tower's max HP within 6 s
        dealt = sum(max(0.0, p.foe_hp.get(k, 0.0) - s.foe_hp.get(k, 0.0)) for k in s.foe_hp)
        if dealt > 0:
            self.recent_foe_damage.append((s.t_s, dealt))
        self.recent_foe_damage = [(t, d) for t, d in self.recent_foe_damage if s.t_s - t <= 6.0]
        top = max(self.max_foe_hp.values(), default=0.0)
        if top and sum(d for _, d in self.recent_foe_damage) >= 0.25 * top and "push" not in self.flags:
            self.flags.add("push")
            ev.append("push_damage")
        if not self.recent_foe_damage:
            self.flags.discard("push")
        # big defense: 4+ enemy troops near our towers, cleared, our towers lost under 10%
        if s.threats_near > self.threat_peak:
            if self.threat_peak == 0:
                self.threat_hp_start = sum(s.my_hp.values())
            self.threat_peak = s.threats_near
        if s.threats_near == 0 and self.threat_peak:
            lost = self.threat_hp_start - sum(s.my_hp.values())
            mine_top = max(self.max_my_hp.values(), default=1.0)
            if self.threat_peak >= 4 and lost < 0.10 * mine_top:
                ev.append("big_defense")
            self.threat_peak = 0
        if p.t_s < 120 <= s.t_s:
            ev.append("double_elixir")
        if s.in_overtime and not p.in_overtime:
            ev.append("overtime")
        end = MATCH_S + (OVERTIME_S if s.in_overtime else 0.0)
        if end - 8 <= s.t_s < end and "final" not in self.flags:
            diff = s.crowns_me - s.crowns_foe
            if diff:
                self.flags.add("final")
                ev.append("final_seconds_lead" if diff > 0 else "final_seconds_down")
        # comeback: we were 1+ crown down and are now level or ahead
        diff = s.crowns_me - s.crowns_foe
        self.worst_diff = min(self.worst_diff, diff)
        if self.worst_diff < 0 and diff >= 0 and (p.crowns_me - p.crowns_foe) < 0:
            ev.append("comeback")
        return ev

    # ---------------------------------------------------------------- choosing
    def _react(self, ev: str) -> str | None:
        chance, table = RULES.get(ev, (0.0, {}))
        if self.mode_name == "nice_low":
            chance, table = LOW_CHANCE.get(ev, 0.0), {"goblin_kiss": 1}
        if self.rng.random() >= chance:
            return None
        return self._pick(table)

    def _pick(self, table: dict[str, int]) -> str | None:
        last = self.sent[-1][1] if self.sent else None
        if self.mode_name == "random":
            if not self.bag:
                self.bag = self.rng.sample(PICTURES, len(PICTURES))
                if self.bag[-1] == last:
                    self.bag.reverse()
            return self.bag.pop()
        opts = {k: w for k, w in table.items() if k in self.mode.allowed and w > 0}
        if len(self.mode.allowed) > 1:
            opts.pop(last, None)               # never the same emote twice in a row (nice_low only has one)
        if not opts:
            return None
        r = self.rng.random() * sum(opts.values())
        for k, w in opts.items():
            r -= w
            if r <= 0:
                return k
        return next(iter(opts))

    def _match_state(self, s: StepState) -> str:
        diff = s.crowns_me - s.crowns_foe
        mine = sum(s.my_hp.values()) / max(1.0, sum(self.max_my_hp.values()))
        foe = sum(s.foe_hp.values()) / max(1.0, sum(self.max_foe_hp.values()))
        edge = mine - foe                     # tower HP edge, -1..1
        if diff >= 2 or (diff == 1 and edge > 0.25):
            return "winning_big"
        if diff == 1 or edge > 0.12:
            return "winning"
        if diff <= -2 or (diff == -1 and edge < -0.25):
            return "losing_big"
        if diff == -1 or edge < -0.12:
            return "losing"
        return "even"

    def _filler_due(self, s: StepState) -> bool:
        """Spread the emotes still owed over the time left (with some randomness)."""
        end = MATCH_S + (OVERTIME_S if s.in_overtime else 0.0)
        left_s = max(8.0, end - s.t_s)
        owed = self.target - len(self.sent)
        if owed <= 0:
            return False
        safe_rate = (self.safe_steps + 5) / (self.steps + 10)
        steps_left = left_s / 0.25 * safe_rate
        gap_steps = self.mode.min_gap_s / 0.25
        return self.rng.random() < min(1.0, owed * (1.0 + 0.5 * owed * gap_steps / max(1.0, steps_left)) / steps_left)

    # ---------------------------------------------------------------- safety
    @staticmethod
    def _safe(s: StepState) -> bool:
        if s.pending_plays or s.since_play_s < 0.8:
            return False                      # a play is in flight: the menu would cover it
        if s.act_prob >= 0.35:
            return False                      # the model is about to play
        if s.threats_near >= 2:
            return False                      # defending: keep the hand free
        return True

    def _send(self, s: StepState, emote: str, why: str) -> str:
        self.sent.append((s.t_s, emote))
        self.last_reason = why
        return emote


def parse_button(text: str) -> tuple[int, int] | None:
    """ "x,y" -> (x, y) in pixels of a 900x2000 screen; None when it is not two numbers."""
    parts = str(text or "").replace(" ", "").split(",")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    x, y = int(parts[0]), int(parts[1])
    return (x, y) if x < 4000 and y < 4000 else None


class EmoteTapper:
    """Sends an emote with any touch object (ADB Touch or rootless IpcTouch): open the menu in one decision
    step, tap the emote at the start of the next one, so the decision loop never sleeps through the menu."""

    def __init__(self, touch, button: tuple[int, int], clock=None) -> None:
        import time
        self.touch, self.button, self._clock = touch, button, clock or time.monotonic
        self.key: str | None = None
        self.opened_at = 0.0

    def _scaled(self, x: int, y: int) -> tuple[int, int]:
        g = self.touch.geometry
        return int(round(x * g.width / 900.0)), int(round(y * g.height / 2000.0))

    def begin(self, key: str) -> bool:
        if self.key is not None or key not in POINTS_900x2000 or getattr(self.touch, "dry_run", False):
            return False
        self.touch.tap(*self._scaled(*self.button))
        self.key, self.opened_at = key, self._clock()
        return True

    def finish(self, sleep=None) -> str | None:
        """Taps the emote of the menu opened last step; returns its key (None when no menu is open)."""
        if self.key is None:
            return None
        import time
        wait = MENU_OPEN_S - (self._clock() - self.opened_at)
        if wait > 0:
            (sleep or time.sleep)(wait)
        key, self.key = self.key, None
        self.touch.tap(*self._scaled(*POINTS_900x2000[key]))
        self.touch.last_play = self._clock()   # the next play keeps its usual gap: the menu is closing
        return key
