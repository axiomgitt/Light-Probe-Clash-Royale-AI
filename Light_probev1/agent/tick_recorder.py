"""Tick-by-tick battle recorder, for imitation learning without re-simulating the battle.

Read-only: it only stores the frames cr_reader already sends to Light, nothing more is read from the game.

For every tick Light reads, it keeps the whole reader frame: every unit (position, height, HP, state, heading,
level, target, deploy time), projectiles and spell areas, both players' elixir, hand, cycle and deck, the cards on
their way (taps not landed yet) and the ability timers. Each card a player taps is also stored as a "play"
(tap tick, card, deck slot, x, y): that is the player's intention. When the taps of the opponent are not in the
frames (Rootless never reads them), their cards are noted from the board instead, once they are there for everyone
to see (BoardPlays): source 'board'. The spot and the ticks are then worked out from what landed.

No personal data: account ids are removed before anything is written. No player name or tag is read by the reader.

Storage: one SQLite file (recordings/replays.db by default), three tables:
  matches  one row per battle (date, mode, decks, winner, crowns, who played the recorded side)
  plays    one row per card or ability: side, kind (play / ability), tap_tick, land_tick, card, deck slot, x, y, source
  frames   the frames of a battle: zlib-compressed JSON lines, one frame per line
Read them with recordings.py (list, export, iterate).
"""
from __future__ import annotations

import json
import re
import queue
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Any

FORMAT = "light-ticks.v1"
LANDING_TICKS = 20                       # a card lands 20 ticks after the tap (measured, always 20)
TICK_MS = 50
DEPLOY_TICKS = 20                        # most units take one second to become active
DEFAULT_DB = Path(__file__).resolve().parents[1] / "recordings" / "replays.db"

# Never written: account ids (the only personal data in a frame) and process details.
PERSONAL_TOP = frozenset({"localAccountId", "pid", "attestation", "attestation_digest"})
PERSONAL_PLAYER = frozenset({"accountId", "accountIdHigh", "accountIdLow"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    format TEXT NOT NULL,
    recorded_on TEXT NOT NULL,          -- date only
    game TEXT,                          -- cr / nulls
    arena TEXT,                         -- e.g. Arena_L3
    mode TEXT,                          -- Trophy Road, Classic Challenge, ... (from the arena)
    recorded_side INTEGER,              -- the side of this device's account (0 or 1)
    recorded_by TEXT,                   -- who played recorded_side: 'human' (observe-only) or 'ai:<model file>'
    deck0 TEXT, deck1 TEXT,             -- JSON: the 8 cards of each side as the reader gives them
    winner INTEGER, crowns0 INTEGER, crowns1 INTEGER,
    trophies0 INTEGER, trophies1 INTEGER,   -- each side's trophies at the start (when the reader gives them)
    first_tick INTEGER, last_tick INTEGER,
    frames INTEGER,                     -- frames stored (one per tick read)
    missing_ticks INTEGER,              -- ticks between first and last that were not read
    plays INTEGER
);
CREATE TABLE IF NOT EXISTS plays (
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    side INTEGER NOT NULL,
    kind TEXT NOT NULL,                 -- 'play' (a card) or 'ability'
    tap_tick INTEGER NOT NULL,
    land_tick INTEGER,                  -- tap_tick + 20 for a card
    card_id INTEGER, card_name TEXT, deck_card_id INTEGER, deck_slot INTEGER, card_parameter INTEGER,
    x INTEGER, y INTEGER,               -- arena units: x 0..18000, y 0..32000 (side 0 at the bottom)
    play_number INTEGER,
    source_object_id INTEGER,           -- the unit whose ability was used
    source TEXT NOT NULL DEFAULT 'tap'  -- 'tap' (exact) or 'board' (seen after landing: ticks and spot worked out)
);
CREATE INDEX IF NOT EXISTS plays_by_match ON plays(match_id, tap_tick);
CREATE TABLE IF NOT EXISTS frames (
    match_id INTEGER PRIMARY KEY REFERENCES matches(id) ON DELETE CASCADE,
    encoding TEXT NOT NULL,             -- 'jsonl+zlib'
    data BLOB NOT NULL
);
"""


# columns added after the first version: an older database gets them on open
ADDED_COLUMNS = {"mode": "TEXT", "trophies0": "INTEGER", "trophies1": "INTEGER"}


def connect(db_path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    have = {row[1] for row in db.execute("PRAGMA table_info(matches)")}
    for name, kind in ADDED_COLUMNS.items():
        if name not in have:
            db.execute(f"ALTER TABLE matches ADD COLUMN {name} {kind}")
    if "source" not in {row[1] for row in db.execute("PRAGMA table_info(plays)")}:
        db.execute("ALTER TABLE plays ADD COLUMN source TEXT NOT NULL DEFAULT 'tap'")
    db.commit()
    return db


def mode_of(arena: str | None) -> str | None:
    """Arena_L<n> = Trophy Road, Arena_Legendary = Classic Challenge (seen on labelled games); else unknown."""
    if not arena:
        return None
    if re.fullmatch(r"Arena_L\d+", arena):
        return "Trophy Road"
    if arena == "Arena_Legendary":
        return "Classic Challenge"
    return None


def trophies_of(frame: dict | None, side: int) -> int | None:
    """A side's trophies, from the player's "trophies" field (a reader that reads it)."""
    for p in (frame or {}).get("players") or ():
        if isinstance(p, dict) and _int(p.get("owner")) == side:
            return _int(p.get("trophies"))
    return None


def clean_frame(raw: dict) -> dict:
    """The frame without personal data (a shallow copy: the frame Light uses is not changed)."""
    out = {k: v for k, v in raw.items() if k not in PERSONAL_TOP}
    players = raw.get("players")
    if isinstance(players, list):
        out["players"] = [{k: v for k, v in p.items() if k not in PERSONAL_PLAYER} if isinstance(p, dict) else p
                          for p in players]
    return out


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _card_name(card_id: int | None) -> str | None:
    if card_id is None:
        return None
    try:
        import name_maps
        return name_maps.card_name(card_id)
    except Exception:
        return None


class BoardPlays:
    """The cards each side played, from the units and spells that appear on the board (nothing from before landing).

    Limits: a Mirror is noted as the card it copied, and a play is missed when its units came and went between
    two readings. Abilities are not noted.
    """

    def __init__(self) -> None:
        self.plays: list[dict] = []
        self._seen: set[Any] = set()
        self._last: dict[tuple[int, int], int] = {}
        self._started = False
        self._tick: int | None = None

    def add(self, frame: dict) -> None:
        import name_maps
        from live_view import SAME_PLAY, base_card

        tick = _int(frame.get("tick"))
        if tick is None:
            return
        unread = tick - self._tick if self._tick is not None else 0
        self._tick = tick
        groups: dict[tuple[int, int], list[dict]] = {}
        for o in frame.get("objects") or ():
            uid = o.get("nativeObjectId") if isinstance(o, dict) else None
            if uid is None or uid in self._seen:
                continue
            self._seen.add(uid)
            side, kind = _int(o.get("owner")), str(o.get("kind") or "")
            if side not in (0, 1) or "tower" in kind or not self._started and not o.get("deploying"):
                continue                      # on the board before the recording started: played at an unknown time
            card = base_card(o.get("cardId"), name_maps._tables()["card_name"])
            if card is None or not name_maps.is_card_own_object(name_maps.card_name(card), o.get("name")):
                continue
            if "Dummy" in str(o.get("name")) or "Turret" in str(o.get("name")):
                continue                      # the hero Musketeer's turret: an ability, not a card
            # a spell card puts down a spell, the others a unit: not the goblins of a barrel nor a hero's effects
            if (card // 1_000_000 == 28) == (kind in ("troop", "building")):
                continue
            groups.setdefault((side, card), []).append(o)
        self._started = True
        for (side, card), found in groups.items():
            spell = card // 1_000_000 == 28
            last, self._last[side, card] = self._last.get((side, card)), tick
            if last is not None and tick - last < (2 * SAME_PLAY if spell else SAME_PLAY):   # Royal Delivery: two parts
                continue
            first = found[0]
            if not spell:
                landing = [o for o in found if o.get("deploying") is not False]
                if not landing and unread < DEPLOY_TICKS:
                    continue                  # already active when it appears: made by an ability or another unit
                first = (landing or found)[0]
            same = [o for o in found if o.get("name") == first.get("name")]
            if spell and isinstance(first.get("projectile"), dict) and first["projectile"].get("destinationX") is not None:
                same = [{"x": first["projectile"]["destinationX"], "y": first["projectile"].get("destinationY")}]
            spot = [[v for v in (_int(o.get(k)) for o in same) if v is not None] for k in ("x", "y")]
            total, left = _int(first.get("deployTimeMs")), _int(first.get("deployRemainingMs"))
            late = max(0, total - left) // TICK_MS if not spell and total is not None and left is not None else 0
            self.plays.append({"owner": side, "cardId": card, "landTick": tick - late,
                               "x": round(sum(spot[0]) / len(spot[0])) if spot[0] else None,
                               "y": round(sum(spot[1]) / len(spot[1])) if spot[1] else None})


PLAY_COLUMNS = ("match_id, side, kind, tap_tick, land_tick, card_id, card_name, deck_card_id, deck_slot, card_parameter,"
                " x, y, play_number, source_object_id, source")


def with_board_plays(rows: list[tuple], board: BoardPlays, recorded_side: int | None) -> list[tuple]:
    """Adds the opponent's cards seen on the board, when the opponent has no taps in the recording."""
    if recorded_side not in (0, 1) or any(r[0] == 1 - recorded_side and r[1] == "play" for r in rows):
        return rows
    seen = [(p["owner"], "play", p["landTick"] - LANDING_TICKS, p["landTick"], p["cardId"], _card_name(p["cardId"]),
             None, None, None, p["x"], p["y"], None, None, "board")
            for p in board.plays if p["owner"] != recorded_side]
    return rows + seen


class TickRecorder:
    """Collects the frames of one battle; compression runs on a background thread so the AI is not slowed."""

    def __init__(self, db_path: str | Path = DEFAULT_DB) -> None:
        self.db_path = Path(db_path)
        self.last_tick: int | None = None
        self.first_tick: int | None = None
        self.ticks: set[int] = set()
        self.plays: dict[tuple, dict] = {}
        self.board = BoardPlays()
        self.decks: dict[int, list] = {}
        self.last_frame: dict | None = None
        self.first_frame: dict | None = None
        self._queue: "queue.Queue[bytes | None]" = queue.Queue()
        self._compressor = zlib.compressobj(6)
        self._chunks: list[bytes] = []
        self._worker = threading.Thread(target=self._compress, name="tick-recorder", daemon=True)
        self._worker.start()
        self.closed = False

    def _compress(self) -> None:
        while True:
            line = self._queue.get()
            if line is None:
                self._chunks.append(self._compressor.flush())
                return
            self._chunks.append(self._compressor.compress(line))

    def add(self, raw: Any) -> None:
        """One reader frame; a frame of a tick already stored is skipped."""
        if self.closed or not isinstance(raw, dict) or not raw.get("ok", True):
            return
        tick = _int(raw.get("tick"))
        if tick is None or tick == self.last_tick:
            return
        frame = clean_frame(raw)
        self.last_tick = tick
        if self.first_tick is None:
            self.first_tick = tick
            self.first_frame = frame
        self.ticks.add(tick)
        self.last_frame = frame
        for p in frame.get("players") or ():
            seat = _int(p.get("owner")) if isinstance(p, dict) else None
            deck = p.get("deck") if seat is not None else None
            if seat is not None and isinstance(deck, list) and len(deck) == 8 and seat not in self.decks:
                self.decks[seat] = deck
        for c in frame.get("commands") or ():
            if not isinstance(c, dict):
                continue
            kind = str(c.get("kind") or "play")
            key = (kind, c.get("owner"), c.get("tapTick"), c.get("playNumber"), c.get("sourceObjectId"))
            if key not in self.plays:
                self.plays[key] = c
        self.board.add(frame)
        self._queue.put(json.dumps(frame, separators=(",", ":")).encode() + b"\n")

    def finish(self, *, game: str | None, arena: str | None, recorded_side: int | None, recorded_by: str,
               winner: int | None) -> int | None:
        """Writes the battle to the database; returns its match id (None if nothing was recorded)."""
        if self.closed:
            return None
        self.closed = True
        self._queue.put(None)
        self._worker.join(timeout=60)
        if not self.ticks or self.first_tick is None or self.last_tick is None:
            return None
        crowns = (self.last_frame or {}).get("crownsRaw") or [None, None]
        first, last = min(self.ticks), max(self.ticks)
        rows = []
        for c in sorted(self.plays.values(), key=lambda c: (_int(c.get("tapTick")) or 0, _int(c.get("owner")) or 0)):
            tap = _int(c.get("tapTick"))
            is_card = str(c.get("kind") or "play") == "play"
            card = _int(c.get("cardId"))
            rows.append((_int(c.get("owner")), "play" if is_card else "ability", tap,
                         tap + LANDING_TICKS if is_card and tap is not None else None,
                         card, _card_name(card) if is_card else None, _int(c.get("deckCardId")),
                         _int(c.get("deckSlot")), _int(c.get("cardParameter")), _int(c.get("x")), _int(c.get("y")),
                         _int(c.get("playNumber")), _int(c.get("sourceObjectId")), "tap"))
        rows = sorted(with_board_plays(rows, self.board, recorded_side), key=lambda r: (r[2] or 0, r[0] or 0))
        db = connect(self.db_path)
        try:
            with db:
                cur = db.execute(
                    "INSERT INTO matches (format, recorded_on, game, arena, mode, recorded_side, recorded_by, deck0, deck1,"
                    " winner, crowns0, crowns1, trophies0, trophies1, first_tick, last_tick, frames, missing_ticks, plays)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (FORMAT, time.strftime("%Y-%m-%d"), game, arena, mode_of(arena), recorded_side, recorded_by,
                     json.dumps(self.decks.get(0)), json.dumps(self.decks.get(1)), winner,
                     _int(crowns[0]) if len(crowns) > 0 else None, _int(crowns[1]) if len(crowns) > 1 else None,
                     trophies_of(self.first_frame, 0), trophies_of(self.first_frame, 1),
                     first, last, len(self.ticks), (last - first + 1) - len(self.ticks), len(rows)))
                match_id = int(cur.lastrowid)
                db.executemany(f"INSERT INTO plays ({PLAY_COLUMNS}) VALUES ({','.join('?' * 15)})",
                               [(match_id, *r) for r in rows])
                db.execute("INSERT INTO frames VALUES (?,?,?)", (match_id, "jsonl+zlib", b"".join(self._chunks)))
        finally:
            db.close()
        self._chunks = []
        return match_id
