"""Read the battles recorded by tick_recorder.py.

    python agent/recordings.py list                      the recorded battles
    python agent/recordings.py plays 3                   the plays of battle 3 (both sides)
    python agent/recordings.py complete                  adds the opponent's plays to battles recorded without them
    python agent/recordings.py export 3 battle3.jsonl.gz battle 3 as a file: line 1 = battle + plays, then one frame per line
    python agent/recordings.py export-all out_folder     every battle, one file each

In Python:
    from recordings import open_db, matches, plays, frames
    for frame in frames(db, 3): ...                      one reader frame per tick, in order
"""
from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
import zlib
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tick_recorder import DEFAULT_DB, PLAY_COLUMNS, BoardPlays, connect, with_board_plays  # noqa: E402


def open_db(path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    db = connect(path)
    db.row_factory = sqlite3.Row
    return db


def matches(db: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM matches ORDER BY id")]


def plays(db: sqlite3.Connection, match_id: int) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM plays WHERE match_id = ? ORDER BY tap_tick, side", (match_id,))]


def frames(db: sqlite3.Connection, match_id: int) -> Iterator[dict]:
    row = db.execute("SELECT encoding, data FROM frames WHERE match_id = ?", (match_id,)).fetchone()
    if row is None:
        return
    if row["encoding"] != "jsonl+zlib":
        raise ValueError(f"unknown frame encoding {row['encoding']!r}")
    for line in zlib.decompress(row["data"]).splitlines():
        if line:
            yield json.loads(line)


def complete(db: sqlite3.Connection, match_id: int) -> int:
    """Adds the opponent's plays, from the stored frames; returns how many were added (0 when they are there)."""
    side = db.execute("SELECT recorded_side FROM matches WHERE id = ?", (match_id,)).fetchone()[0]
    rows = [(r["side"], r["kind"]) for r in plays(db, match_id)]
    board = BoardPlays()
    for frame in frames(db, match_id):
        board.add(frame)
    added = [r for r in with_board_plays(rows, board, side) if len(r) > 2] if side in (0, 1) else []
    with db:
        db.executemany(f"INSERT INTO plays ({PLAY_COLUMNS}) VALUES ({','.join('?' * 15)})",
                       [(match_id, *r) for r in added])
        db.execute("UPDATE matches SET plays = ? WHERE id = ?", (len(rows) + len(added), match_id))
    return len(added)


def export(db: sqlite3.Connection, match_id: int, out: Path) -> int:
    match = db.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if match is None:
        raise SystemExit(f"no battle {match_id}")
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with gzip.open(out, "wt", encoding="utf-8") as f:
        f.write(json.dumps({"match": dict(match), "plays": plays(db, match_id)}) + "\n")
        for frame in frames(db, match_id):
            f.write(json.dumps(frame, separators=(",", ":")) + "\n")
            count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("complete")
    p = sub.add_parser("plays")
    p.add_argument("match_id", type=int)
    e = sub.add_parser("export")
    e.add_argument("match_id", type=int)
    e.add_argument("out")
    a = sub.add_parser("export-all")
    a.add_argument("folder")
    args = ap.parse_args(argv)
    db = open_db(args.db)
    if args.cmd == "list":
        for m in matches(db):
            trophies = f"  trophies {m['trophies0']}-{m['trophies1']}" if m.get("trophies0") is not None else ""
            print(f"#{m['id']}  {m['recorded_on']}  {m['mode'] or m['arena'] or '?'}{trophies}  side {m['recorded_side']} = {m['recorded_by']}"
                  f"  winner {m['winner']}  crowns {m['crowns0']}-{m['crowns1']}  ticks {m['first_tick']}-{m['last_tick']}"
                  f"  frames {m['frames']} (missing {m['missing_ticks']})  plays {m['plays']}")
    elif args.cmd == "complete":
        for m in matches(db):
            print(f"battle {m['id']}: {complete(db, m['id'])} opponent plays added")
    elif args.cmd == "plays":
        for r in plays(db, args.match_id):
            what = (r["card_name"] or r["card_id"]) if r["kind"] == "play" else f"ability of unit {r['source_object_id']}"
            where = f" at ({r['x']}, {r['y']})" if r["kind"] == "play" else ""
            print(f"tick {r['tap_tick']:>5}  side {r['side']}  {what}{where}"
                  f"{'  (seen on the board)' if r['source'] == 'board' else ''}")
    elif args.cmd == "export":
        n = export(db, args.match_id, Path(args.out))
        print(f"{n} frames written to {args.out}")
    else:
        folder = Path(args.folder)
        for m in matches(db):
            n = export(db, m["id"], folder / f"battle_{m['id']:05d}.jsonl.gz")
            print(f"battle {m['id']}: {n} frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
