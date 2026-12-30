"""Session stop rules on the rating: trophies, medals (Path of Legends) or league steps.

    +/- number of the battle -> RatingTracker -> rating_stop_reason() -> stop or go on

It is counted before Play Again is tapped, so a stop lands before the next battle starts. On Clash Royale the number
comes from the trophies of both players, which the game gives (trophy_change); elsewhere, and for losses, it is read
on the end screen. A number that cannot be read counts as a usual one: a rule must never wait for a reading. The OCR is Windows' own (Windows.Media.Ocr through PowerShell, ocr_words.ps1): no extra
Python package, nothing leaves the PC. Everything but the OCR call is pure logic, testable without MuMu.
"""
from __future__ import annotations

import io
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
OCR_SCRIPT = HERE / "ocr_words.ps1"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ladder key -> (config prefix, unit shown in logs, needs the end-screen reading, usual loss size)
LADDERS = {
    "trophies": ("tr", "trophies", True, 30),
    "medals": ("md", "medals", True, 40),
    "steps": ("st", "league steps", False, 1),
}
CFG_KEYS = ("ladder", "drop_from", "floor_on") + tuple(
    f"{p}_{k}" for p, *_ in LADDERS.values() for k in ("down", "up", "cur", "floor", "target"))


# ----------------------------------------------------------------------------- rating tracking
@dataclass
class RatingTracker:
    """Rating change since PLAY: net change and the drop from the best point reached."""
    net: int = 0
    peak: int = 0
    matches: int = 0
    unread: int = 0
    last_loss: int = 0

    def add(self, delta: int) -> None:
        self.net += int(delta)
        self.peak = max(self.peak, self.net)
        self.matches += 1
        if delta < 0:
            self.last_loss = -int(delta)

    @property
    def drawdown(self) -> int:
        return self.peak - self.net

    def as_dict(self) -> dict:
        return {"net": self.net, "peak": self.peak, "drawdown": self.drawdown,
                "matches": self.matches, "unread": self.unread}


# What a battle of this mode changes (tick_recorder.mode_of). Challenges, training and friendly battles change nothing.
MODES = {"trophies": ("Trophy Road",), "medals": ("Ultimate Champion", "Path of Legends")}


def trophy_change(mine: int | None, enemy: int | None, won: bool) -> int | None:
    """Trophies of a Trophy Road battle, from those both players had before it. On 73 recorded battles followed by
    another one: 70 exact, one off by 1, and two losses at the 10000 gate, where the game takes less."""
    if type(mine) is not int or type(enemy) is not int or abs(enemy - mine) > 360:
        return None
    n = int(30 + ((enemy - mine) if won else (mine - enemy)) / 12)
    return n if won else -n


def usual_change(rc: "RuleConfig", tr: RatingTracker, won: bool) -> int:
    n = LADDERS[rc.ladder][3]
    return n if won else -(tr.last_loss or n)


def step_delta(won: bool | None) -> int:
    """League steps: +1 per win, -1 per loss."""
    return 1 if won is True else -1 if won is False else 0


@dataclass
class RuleConfig:
    ladder: str = "trophies"
    down: int = 0               # stop when the rating drops by this much (0 = off)
    up: int = 0                 # stop when the rating rises by this much (0 = off)
    drop_from: str = "peak"     # "peak": drop from the best point of the session; "start": net loss since PLAY
    floor_on: bool = False
    current: int = 0            # rating now (kept up to date after every match)
    floor: int = 0              # stop before one more loss could take the rating below this (0 = off)
    target: int = 0             # stop once the rating reaches this (0 = off)

    @classmethod
    def from_cfg(cls, cfg: dict) -> "RuleConfig":
        ladder = cfg.get("ladder") if cfg.get("ladder") in LADDERS else "trophies"
        p = LADDERS[ladder][0]

        def num(key: str) -> int:
            try:
                return int(cfg.get(f"{p}_{key}", 0) or 0)
            except (TypeError, ValueError):
                return 0
        return cls(ladder=ladder, down=max(0, num("down")), up=max(0, num("up")),
                   drop_from="start" if cfg.get("drop_from") == "start" else "peak",
                   floor_on=bool(cfg.get("floor_on", False)), current=num("cur"),
                   floor=max(0, num("floor")), target=max(0, num("target")))

    def to_dict(self) -> dict:
        return {"ladder": self.ladder, "down": self.down, "up": self.up, "drop_from": self.drop_from,
                "floor_on": self.floor_on, "current": self.current, "floor": self.floor, "target": self.target}

    @classmethod
    def from_dict(cls, d: dict) -> "RuleConfig":
        rc = cls()
        for k in rc.to_dict():
            if k in d:
                setattr(rc, k, type(getattr(rc, k))(d[k]))
        if rc.ladder not in LADDERS:
            rc.ladder = "trophies"
        return rc

    @property
    def knows_current(self) -> bool:
        """Floor and target need the current number. 0 trophies or medals means it was never filled in
        (league steps really start at 0)."""
        return self.current != 0 or self.ladder == "steps"

    @property
    def active(self) -> bool:
        known = self.knows_current or self.ladder == "trophies"      # Clash Royale gives the trophies: see sync()
        return bool(self.down or self.up or (self.floor_on and known and (self.floor or self.target)))

    @property
    def needs_reading(self) -> bool:
        """True when a rule depends on the end screen's +/- number (trophies or medals)."""
        return self.active and LADDERS[self.ladder][2]


def rating_stop_reason(rc: RuleConfig, tr: RatingTracker) -> str | None:
    """The reason to stop now, or None. Checked after each match, before Play Again."""
    unit = LADDERS[rc.ladder][1]
    if rc.up and tr.net >= rc.up:
        return f"{unit} up {tr.net:+d} this session (limit +{rc.up})"
    if rc.down:
        drop = tr.drawdown if rc.drop_from == "peak" else -tr.net
        if drop >= rc.down:
            where = f"from the session best ({tr.peak:+d})" if rc.drop_from == "peak" else "since PLAY"
            return f"{unit} dropped {drop} {where} (limit {rc.down})"
    if rc.floor_on and rc.knows_current:
        if rc.target and rc.current >= rc.target:
            return f"reached {rc.current} {unit} (target {rc.target})"
        if rc.floor:
            risk = tr.last_loss or LADDERS[rc.ladder][3]
            if rc.current - risk < rc.floor:
                return f"floor protection: {rc.current} {unit}, one more loss (~{risk}) could go below {rc.floor}"
    return None


class SessionRating:
    """What the bridge keeps for a session: the rules, the running total, and the reason to stop."""

    def __init__(self, rc: RuleConfig) -> None:
        self.rc, self.tracker = rc, RatingTracker()
        # Only follow a current number that was given: counting from an empty field would invent one.
        self.track = rc.knows_current and bool(rc.floor_on or rc.current)
        self.first_start: int | None = None
        self._given = rc.current              # the number typed by the player, to tell when they change it

    def start_reason(self) -> str | None:
        """A reason not to start at all: the current number already meets the floor or the target."""
        return rating_stop_reason(self.rc, self.tracker)

    def sync(self, trophies_at_start: int | None) -> None:
        """The game's own trophy count at the start of the match just played (Clash Royale in ADB mode): puts
        right what the end screens before it could not tell. Without it the total only comes from the screens."""
        if self.rc.ladder != "trophies" or not isinstance(trophies_at_start, int) or trophies_at_start < 0:
            return
        if self.first_start is None:
            self.first_start = trophies_at_start - self.tracker.net      # what the screens said before this first count
        missed = trophies_at_start - self.first_start - self.tracker.net
        if missed:
            self.tracker.net += missed
            self.tracker.peak = max(self.tracker.peak, self.tracker.net)
        if self.track or self.rc.floor_on:
            self.rc.current, self.track = trophies_at_start, True

    def change_rules(self, rc: RuleConfig) -> None:
        """New limits given during the session: what was won and lost so far stays."""
        followed = self.rc.current if self.track and rc.ladder == self.rc.ladder and rc.knows_current else None
        if rc.ladder != self.rc.ladder:
            self.tracker, self.first_start = RatingTracker(), None       # trophies and medals are not the same count
        if followed is not None and rc.current == self._given:
            rc.current = followed
        self.rc, self._given = rc, rc.current if followed is None or rc.current != followed else self._given
        self.track = rc.knows_current and bool(rc.floor_on or rc.current)

    def apply(self, delta: int) -> str | None:
        self.tracker.add(delta)
        if self.track:
            self.rc.current += int(delta)
        return rating_stop_reason(self.rc, self.tracker)

    def status(self, delta: int | None, seen: str = "") -> dict:
        if self.track and delta is not None:
            self._given = self.rc.current        # the window shows this number from now on: another one is the player's
        return {"ladder": self.rc.ladder, "unit": LADDERS[self.rc.ladder][1], "delta": delta,
                "current": self.rc.current, "track_current": self.track,
                "ocr": seen[:120], **self.tracker.as_dict()}


class SessionTrophies:
    """The trophies shown for the session: what the player had at its first battle, and what each battle changed.
    Clash Royale gives the count at the start of a battle. What the battle just finished changed is worked out
    (trophy_change) until the next one starts and tells the exact count. No rule depends on it."""
    GATE = 10000        # a loss does not go below it

    def __init__(self, last: int | None = None) -> None:
        self.start: int | None = None
        self.now = last                       # before the first battle: the last count known
        self.battles: list[dict] = []
        self._at: int | None = None           # count at the start of the battle being played

    def battle(self, count) -> None:
        """The count at the start of the battle being played. Can be said again, and put right, until its result."""
        if type(count) is not int or not 0 <= count <= 100000 or count == self._at:
            return
        before = self.battles[-1] if self.battles else None
        if before is None or self.start is None:
            self.start = count
        if before and before["at"] is not None:
            before["delta"] = count - before["at"]
        self._at = self.now = count

    def result(self, res: dict) -> None:
        self.battle(res.get("trophies_start"))
        at, won, delta = self._at, res.get("won"), None
        if at is not None and res.get("terminated"):
            delta = 0
            if won is not None and res.get("battle_mode") in MODES["trophies"]:
                delta = trophy_change(at, res.get("trophies_enemy"), won)
                if delta is None:
                    delta = LADDERS["trophies"][3] * (1 if won else -1)
                if at >= self.GATE:
                    delta = max(delta, self.GATE - at)
        self.battles.append({"at": at, "won": won, "delta": delta})
        self._at, self.now = None, self.now if at is None else at + (delta or 0)

    def interrupted(self) -> None:
        if self._at is not None:
            self.result({})

    def as_dict(self) -> dict:
        return {"start": self.start, "now": self.now, "net": 0 if self.start is None else self.now - self.start,
                "battles": [b["delta"] for b in self.battles[-12:]]}


# ----------------------------------------------------------------------------- end-screen reading
_SIGNED = re.compile(r"([+\-−–])\s?(\d{1,3})(?!\d)")


def pick_delta(words: list[dict], height: int, won: bool | None, min_y_frac: float = 0.0) -> int | None:
    """The player's rating change among OCR words. The sign must agree with the result (a win never reads
    as a loss); anything ambiguous gives None: never guess."""
    if won is None:
        return None
    lines: dict[int, list[dict]] = {}
    for w in words:
        if float(w.get("y", 0)) + float(w.get("h", 0)) / 2 < height * min_y_frac:
            continue
        lines.setdefault(int(float(w.get("y", 0)) // 20), []).append(w)
    found: set[int] = set()
    for ws in lines.values():
        ws.sort(key=lambda w: float(w.get("x", 0)))
        text = " ".join(str(w.get("t", "")) for w in ws)
        for m in _SIGNED.finditer(text):
            val = int(m.group(2)) * (1 if m.group(1) == "+" else -1)
            if 0 < abs(val) < 200 and (val > 0) == bool(won):
                found.add(val)
    return next(iter(found)) if len(found) == 1 else None


def ocr_words(png: bytes, *, timeout: float = 20.0) -> tuple[list[dict], int]:
    """Words and their boxes in a PNG image, read by Windows.Media.Ocr. Returns (words, image height)."""
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "shot.png"
        path.write_bytes(png)
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(OCR_SCRIPT),
                            str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0 or not r.stdout.strip():
        lines = (r.stderr or "no OCR output").strip().splitlines()
        raise RuntimeError(lines[-1][:200] if lines else "no OCR output")
    data = json.loads(r.stdout, strict=False)       # one badly read character must not lose the whole screen
    words = data.get("words") or []
    if isinstance(words, dict):
        words = [words]
    return words, int(data.get("h") or 0)


def rgba_to_png(width: int, height: int, data) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.frombytes("RGBA", (int(width), int(height)), bytes(data)).convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def _variants(png: bytes) -> list[bytes]:
    """The lower part of the end screen (our banner), in the four forms Windows OCR reads best.

    Game text is white with a dark outline: keeping only the white fill, as dark text on white, beats the plain
    picture. On 28 pictures with usual trophy numbers drawn over a battle, these four read 27, none wrong."""
    from PIL import Image, ImageChops, ImageFilter
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    crop = img.crop((0, int(h * 0.40), w, int(h * 0.97)))
    r, g, b = crop.split()
    white = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda v: 0 if v > 200 else 255)

    def scaled(im, k: float):
        return im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
    big = min(2.0, 2400 / max(crop.size))
    out = []
    for im in (scaled(white, min(1.5, big)).filter(ImageFilter.GaussianBlur(1.2)), scaled(white, 0.6),
               scaled(white, big), scaled(crop, big)):
        buf = io.BytesIO()
        im.save(buf, "PNG")
        out.append(buf.getvalue())
    return out


def read_result_delta(png: bytes, won: bool | None) -> tuple[int | None, str]:
    """(+/- rating change, the OCR text it came from) from an end-screen screenshot; None when unsure."""
    seen = []
    for img in _variants(png):
        words, h = ocr_words(img)
        seen.append(" ".join(str(w.get("t", "")) for w in words)[:160])
        val = pick_delta(words, h, won)
        if val is not None:
            return val, seen[-1]
    return None, " | ".join(seen)


def ocr_available() -> tuple[bool, str]:
    """Check setup: Windows OCR reads a generated "+30" (about 2 s)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (480, 160), "white")
        try:
            font = ImageFont.truetype("arialbd.ttf", 96)
        except OSError:
            font = ImageFont.load_default()
        ImageDraw.Draw(img).text((40, 20), "+30", fill="black", font=font)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        words, h = ocr_words(buf.getvalue())
    except Exception as err:
        return False, f"{type(err).__name__}: {err}"[:200]
    text = " ".join(str(w.get("t", "")) for w in words)
    return pick_delta(words, h, True) == 30, text or "(nothing read)"
