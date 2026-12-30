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
UNDERGROUND = 6                          # stateRaw of a Miner on its way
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
    arena TEXT,                         -- raw arena name (e.g. Arena_L17, Arena1)
    arena_gid INTEGER,                  -- raw arenas.csv gid (54xxxxxx)
    mode TEXT,                          -- display label (raw game_mode/arena fallback if unknown)
    game_mode TEXT,                     -- raw LogicGameModeData name (e.g. Ranked1v1_NewArena, Ladder)
    game_mode_gid INTEGER,              -- raw LogicGameModeData gid (72xxxxxx)
    mode_template TEXT,                 -- raw mode template (e.g. Template_48_Ranked10)
    mode_template_gid INTEGER,          -- raw mode template gid
    recorded_side INTEGER,              -- the side of this device's account (0 or 1)
    recorded_by TEXT,                   -- who played recorded_side: 'human' (observe-only) or 'ai:<model file>'
    model_bridge TEXT,                  -- model adapter/architecture (e.g. Light V4, Mastermind, Plan C, ...)
    checkpoint_sha256 TEXT,             -- SHA-256 of AI checkpoint (NULL for human)
    game_version TEXT,                  -- Clash Royale build version (e.g. 172612006)
    abi TEXT,                           -- game ABI (e.g. x86_64, arm64-v8a)
    reader TEXT,                        -- reader backend ('rootless' or 'adb_root')
    app_version TEXT,                   -- Light AI version (e.g. 1.5.1)
    deck0 TEXT, deck1 TEXT,             -- JSON: raw deck entries from reader (or observed plays if hidden)
    deck0_complete INTEGER, deck1_complete INTEGER, -- 1 when all 8 cards are known, 0 if partial observed
    winner INTEGER, crowns0 INTEGER, crowns1 INTEGER,
    terminated INTEGER,                 -- 1 = full normal finish, 0 = partial/aborted
    trophies0 INTEGER, trophies1 INTEGER,   -- each side's trophies at the start (raw memory read)
    medals0 INTEGER, medals1 INTEGER,       -- each side's UC medals at the start (raw memory read)
    sampling_mode TEXT,                 -- AI sampling mode ('hybrid', 'stochastic', 'deterministic', 'adapter')
    confirmed_plays INTEGER,            -- AI tap plays confirmed on board
    failed_plays INTEGER,               -- AI tap plays expired/unconfirmed
    avg_elixir REAL,                    -- average elixir held across decisions
    inference_ms_median REAL,           -- median model inference latency (ms)
    obs_ms_median REAL,                 -- median probe observation latency (ms)
    humanized_touch INTEGER,            -- 1 = humanized touch active, 0 = plain taps
    first_tick INTEGER, last_tick INTEGER,
    frames INTEGER,                     -- frames stored (one per tick read)
    missing_ticks INTEGER,              -- ticks between first and last that were not read
    plays INTEGER,
    uploaded_at TEXT                    -- UTC ISO timestamp when uploaded via opt-in telemetry (NULL = pending)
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
ADDED_COLUMNS = {
    "arena_gid": "INTEGER",
    "mode": "TEXT",
    "game_mode": "TEXT",
    "game_mode_gid": "INTEGER",
    "mode_template": "TEXT",
    "mode_template_gid": "INTEGER",
    "model_bridge": "TEXT",
    "checkpoint_sha256": "TEXT",
    "game_version": "TEXT",
    "abi": "TEXT",
    "reader": "TEXT",
    "app_version": "TEXT",
    "deck0_complete": "INTEGER",
    "deck1_complete": "INTEGER",
    "terminated": "INTEGER",
    "trophies0": "INTEGER",
    "trophies1": "INTEGER",
    "medals0": "INTEGER",
    "medals1": "INTEGER",
    "sampling_mode": "TEXT",
    "confirmed_plays": "INTEGER",
    "failed_plays": "INTEGER",
    "avg_elixir": "REAL",
    "inference_ms_median": "REAL",
    "obs_ms_median": "REAL",
    "humanized_touch": "INTEGER",
    "uploaded_at": "TEXT",
    "upload_tries": "INTEGER",              # failed attempts (network or server), so one battle never blocks the others
    "upload_after": "TEXT",                 # date: refused by the server, not sent again before that day
}


def _add_column(db: sqlite3.Connection, change: str) -> None:
    try:
        db.execute("ALTER TABLE " + change)
    except sqlite3.OperationalError as err:
        if "duplicate column" not in str(err).lower():      # the app and the bridge can upgrade the file at the same moment
            raise


def connect(db_path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    have = {row[1] for row in db.execute("PRAGMA table_info(matches)")}
    for name, kind in ADDED_COLUMNS.items():
        if name not in have:
            _add_column(db, f"matches ADD COLUMN {name} {kind}")
    if "source" not in {row[1] for row in db.execute("PRAGMA table_info(plays)")}:
        _add_column(db, "plays ADD COLUMN source TEXT NOT NULL DEFAULT 'tap'")
    db.commit()
    return db


def mode_of(
    arena: str | None,
    game_mode: str | None = None,
    mode_template: str | None = None,
    *,
    has_medals: bool = False,
) -> str | None:
    """Classify the battle mode from authoritative LogicGameModeData / template first, then arena fallback."""
    gm = (game_mode or "").strip()
    tpl = (mode_template or "").strip()
    gm_low = gm.lower()
    tpl_low = tpl.lower()
    if gm:
        if "ranked1v1" in gm_low or "pathoflegends" in gm_low:
            if "ranked10" in tpl_low or has_medals:
                return "Ultimate Champion"
            return "Path of Legends"
        if "pve" in gm_low or "training" in gm_low:
            return "Training Camp"
        if "friendly" in gm_low:
            return "Friendly Battle"
        if "duel" in gm_low:
            return "Duel"
        if "teamvsteam" in gm_low or "2v2" in gm_low:
            return "2v2"
        if "challenge" in gm_low:
            if "grand" in gm_low or "grand" in tpl_low:
                return "Grand Challenge"
            if "classic" in gm_low or "classic" in tpl_low:
                return "Classic Challenge"
            return "Challenge"
        if "ladder" in gm_low:
            return "Trophy Road"
        return gm
    if not arena:
        return None
    if arena == "TrainingCamp":
        return "Training Camp"
    if re.fullmatch(r"Arena_?L?\d+", arena):
        return "Trophy Road"
    if arena == "Arena_Legendary":
        return "Classic Challenge"
    return arena


def trophies_of(frame: dict | None, side: int) -> int | None:
    """A side's trophies, from the player's "trophies" field (a reader that reads it)."""
    for p in (frame or {}).get("players") or ():
        if isinstance(p, dict) and _int(p.get("owner")) == side:
            return _int(p.get("trophies"))
    return None


def medals_of(frame: dict | None, side: int) -> int | None:
    """A side's Ultimate Champion medals, from the player's "medals" field."""
    for p in (frame or {}).get("players") or ():
        if isinstance(p, dict) and _int(p.get("owner")) == side:
            val = _int(p.get("medals"))
            return val if val is not None and val > 0 else None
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
        self._deploys = False                 # the reader tells which units are being deployed
        self._digging: dict[Any, dict] = {}   # Miners under the ground: their spot is known when they come out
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
            if uid in self._digging and _int(o.get("stateRaw")) != UNDERGROUND:
                self.plays.append({**self._digging.pop(uid), "x": _int(o.get("x")), "y": _int(o.get("y"))})
            if uid is None or uid in self._seen:
                continue
            self._seen.add(uid)
            side, kind = _int(o.get("owner")), str(o.get("kind") or "")
            if side not in (0, 1) or "tower" in kind or not self._started and not o.get("deploying"):
                continue                      # on the board before the recording started: played at an unknown time
            card = base_card(o.get("cardId"), name_maps._tables()["card_name"])
            if card is None:
                continue
            is_spell = card // 1_000_000 == 28
            if o.get("deployTimeMs") is not None:
                self._deploys = True
            elif not self._deploys and kind == "spell" and not is_spell and (_int(o.get("landTick")) or -1) > 0:
                kind = "troop"                # a reader without the unit details calls a hero a spell
            if not name_maps.is_card_own_object(name_maps.card_name(card), o.get("name"), kind):
                continue
            if "Dummy" in str(o.get("name")) or "Turret" in str(o.get("name")):
                continue                      # the hero Musketeer's turret: an ability, not a card
            # a spell card puts down a spell, the others a unit: not the goblins of a barrel nor a hero's effects
            if is_spell == (kind in ("troop", "building")):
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
                # the Miner digs: it never shows as being deployed. A reader without the unit details only has landTick.
                landing = [o for o in found if o.get("deploying") is not False or o.get("name") == "Miner"
                           or not self._deploys and (_int(o.get("landTick")) or -1) > 0]
                if not landing and unread < DEPLOY_TICKS:
                    continue                  # already active when it appears: made by an ability or another unit
                first = (landing or found)[0]
            same = [o for o in found if o.get("name") == first.get("name")]
            aims = [o["projectile"] for o in same if isinstance(o.get("projectile"), dict)
                    and o["projectile"].get("destinationX") is not None]
            if spell and aims:                # Arrows: several shots around the spot, the first one can be without an aim
                same = [{"x": a["destinationX"], "y": a.get("destinationY")} for a in aims]
            spot = [[v for v in (_int(o.get(k)) for o in same) if v is not None] for k in ("x", "y")]
            total, left = _int(first.get("deployTimeMs")), _int(first.get("deployRemainingMs"))
            late = max(0, total - left) // TICK_MS if not spell and total is not None and left is not None else 0
            play = {"owner": side, "cardId": card, "landTick": tick - late,
                    "x": round(sum(spot[0]) / len(spot[0])) if spot[0] else None,
                    "y": round(sum(spot[1]) / len(spot[1])) if spot[1] else None}
            if first.get("name") == "Miner" and _int(first.get("stateRaw")) == UNDERGROUND:
                self._digging[first["nativeObjectId"]] = play
            else:
                self.plays.append(play)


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
        self.arena: str | None = None
        self.arena_gid: int | None = None
        self.game_mode: str | None = None
        self.game_mode_gid: int | None = None
        self.mode_template: str | None = None
        self.mode_template_gid: int | None = None
        self.ended_seen: bool = False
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
        """One reader frame; a frame of a tick already stored, or older, is skipped."""
        if self.closed or not isinstance(raw, dict) or not raw.get("ok", True):
            return
        tick = _int(raw.get("tick"))
        if tick is None or (self.last_tick is not None and tick <= self.last_tick):
            return
        frame = clean_frame(raw)
        self.last_tick = tick
        if self.first_tick is None:
            self.first_tick = tick
            self.first_frame = frame
        self.ticks.add(tick)
        self.last_frame = frame
        if frame.get("ended"):
            self.ended_seen = True
        if self.arena is None and isinstance(frame.get("arena"), str) and frame["arena"]:
            self.arena = frame["arena"]
        if self.arena_gid is None:
            self.arena_gid = _int(frame.get("arenaGid"))
        if self.game_mode is None and isinstance(frame.get("gameMode"), str) and frame["gameMode"]:
            self.game_mode = frame["gameMode"]
        if self.game_mode_gid is None:
            self.game_mode_gid = _int(frame.get("gameModeGid"))
        if self.mode_template is None and isinstance(frame.get("modeTemplate"), str) and frame["modeTemplate"]:
            self.mode_template = frame["modeTemplate"]
        if self.mode_template_gid is None:
            self.mode_template_gid = _int(frame.get("modeTemplateGid"))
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

    def finish(
        self,
        *,
        game: str | None,
        arena: str | None,
        recorded_side: int | None,
        recorded_by: str,
        winner: int | None,
        game_mode: str | None = None,
        mode_template: str | None = None,
        checkpoint_sha256: str | None = None,
        model_bridge: str | None = None,
        game_version: str | None = None,
        abi: str | None = None,
        reader: str | None = None,
        app_version: str | None = None,
        terminated: bool | int | None = None,
        sampling_mode: str | None = None,
        confirmed_plays: int | None = None,
        failed_plays: int | None = None,
        avg_elixir: float | None = None,
        inference_ms_median: float | None = None,
        obs_ms_median: float | None = None,
        humanized_touch: bool | int | None = None,
        arena_gid: int | None = None,
        game_mode_gid: int | None = None,
        mode_template_gid: int | None = None,
    ) -> int | None:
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

        # Reconstruct observed deck from plays for any side whose 8-card deck was not sent by the reader (e.g. opponent on CR).
        final_decks: dict[int, list | None] = {}
        deck_complete: dict[int, int] = {}
        for seat in (0, 1):
            full = self.decks.get(seat)
            if isinstance(full, list) and len(full) == 8:
                final_decks[seat] = [{**c, "name": c.get("name") or _card_name(_int(c.get("cardId")))} if isinstance(c, dict) else c for c in full]
                deck_complete[seat] = 1
            else:
                seen_ids: list[int] = []
                observed: list[dict[str, Any]] = []
                for r in rows:
                    if r[0] == seat and r[1] == "play" and r[4] is not None and r[4] not in seen_ids:
                        seen_ids.append(r[4])
                        observed.append({"cardId": r[4], "name": r[5], "observed": True})
                final_decks[seat] = observed if observed else None
                deck_complete[seat] = 1 if len(observed) == 8 else 0

        ar = arena or self.arena
        ar_gid = arena_gid if arena_gid is not None else self.arena_gid
        gm = game_mode or self.game_mode
        gm_gid = game_mode_gid if game_mode_gid is not None else self.game_mode_gid
        tpl = mode_template or self.mode_template
        tpl_gid = mode_template_gid if mode_template_gid is not None else self.mode_template_gid
        m0 = medals_of(self.first_frame, 0) or medals_of(self.last_frame, 0)
        m1 = medals_of(self.first_frame, 1) or medals_of(self.last_frame, 1)
        t0 = trophies_of(self.first_frame, 0)
        t1 = trophies_of(self.first_frame, 1)
        if t0 is None:
            t0 = trophies_of(self.last_frame, 0)
        if t1 is None:
            t1 = trophies_of(self.last_frame, 1)
        term_val = (1 if terminated else 0) if terminated is not None else (1 if self.ended_seen else 0)
        hum_val = (1 if humanized_touch else 0) if humanized_touch is not None else None

        db = connect(self.db_path)
        try:
            with db:
                cols = (
                    "format, recorded_on, game, arena, arena_gid, mode, game_mode, game_mode_gid,"
                    " mode_template, mode_template_gid, recorded_side, recorded_by, model_bridge,"
                    " checkpoint_sha256, game_version, abi, reader, app_version,"
                    " deck0, deck1, deck0_complete, deck1_complete,"
                    " winner, crowns0, crowns1, terminated,"
                    " trophies0, trophies1, medals0, medals1,"
                    " sampling_mode, confirmed_plays, failed_plays, avg_elixir,"
                    " inference_ms_median, obs_ms_median, humanized_touch,"
                    " first_tick, last_tick, frames, missing_ticks, plays"
                )
                vals = (
                    FORMAT, time.strftime("%Y-%m-%d"), game, ar, ar_gid,
                    mode_of(ar, gm, tpl, has_medals=(m0 is not None or m1 is not None)),
                    gm, gm_gid, tpl, tpl_gid, recorded_side, recorded_by, model_bridge,
                    checkpoint_sha256, str(game_version) if game_version is not None else None,
                    str(abi) if abi is not None else None, reader, app_version,
                    json.dumps(final_decks.get(0)), json.dumps(final_decks.get(1)),
                    deck_complete[0], deck_complete[1],
                    winner,
                    _int(crowns[0]) if len(crowns) > 0 else None,
                    _int(crowns[1]) if len(crowns) > 1 else None,
                    term_val,
                    t0, t1, m0, m1,
                    sampling_mode, confirmed_plays, failed_plays, avg_elixir,
                    inference_ms_median, obs_ms_median, hum_val,
                    first, last, len(self.ticks), (last - first + 1) - len(self.ticks), len(rows),
                )
                cur = db.execute(f"INSERT INTO matches ({cols}) VALUES ({','.join('?' * len(vals))})", vals)
                match_id = int(cur.lastrowid)
                db.executemany(f"INSERT INTO plays ({PLAY_COLUMNS}) VALUES ({','.join('?' * 15)})",
                               [(match_id, *r) for r in rows])
                db.execute("INSERT INTO frames VALUES (?,?,?)", (match_id, "jsonl+zlib", b"".join(self._chunks)))
        finally:
            db.close()
        self._chunks = []
        return match_id
