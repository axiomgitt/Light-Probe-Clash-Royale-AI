"""Read and record battles in recordings/replays.db (tick_recorder.py).

    python agent/recordings.py list                      the recorded battles
    python agent/recordings.py show 3                    detailed metadata (mode, ratings, decks, outcome, model)
    python agent/recordings.py plays 3                   the plays of battle 3 (both sides)
    python agent/recordings.py complete                  adds the opponent's plays to battles recorded without them
    python agent/recordings.py export 3 battle3.jsonl.gz battle 3 as a file: line 1 = battle + plays, then one frame per line
    python agent/recordings.py export-all out_folder     every battle, one file each
    python agent/recordings.py record [--instance N]     record live human gameplay / replays with NO AI model needed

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


def _deck_len(raw: str | None) -> int:
    try:
        v = json.loads(raw or "null")
        return len(v) if isinstance(v, list) else 0
    except ValueError:
        return 0


def _side_ok(frame: dict) -> bool:
    """The reader knows which side is the player of this PC (local_side.py). Never true for a replay of others."""
    return bool(frame.get("sideKnown", True) or frame.get("sideHint") == "account")


def record_live(
    db_path: str | Path = DEFAULT_DB,
    *,
    instance: int | None = None,
    max_matches: int = 1,
    max_seconds: float = 0.0,
    telemetry_url: str | None = None,
) -> list[int]:
    """Record live human gameplay (or TV Royale replays) directly via RootlessProbe without loading any AI model."""
    import time
    from rootless.rootless_probe import RootlessProbe
    from tick_recorder import TickRecorder

    probe = RootlessProbe(instance_index=instance)
    saved: list[int] = []
    try:
        while max_matches <= 0 or len(saved) < max_matches:
            print("[RECORD] Waiting for a battle or replay in MuMu...", flush=True)
            raw, side_wait = None, 0.0
            while True:
                try:
                    st = probe.observe()
                    if isinstance(st, dict) and st.get("ok") and not st.get("ended"):
                        side_wait = side_wait or time.monotonic() + 2.0
                        if _side_ok(st) or time.monotonic() > side_wait:     # a replay never proves it
                            raw = st
                            break
                except Exception:
                    pass
                time.sleep(0.4)
            arena = None
            arena_gid = None
            try:
                bi = probe.battle_info()
                for r in (bi or {}).get("refs") or ():
                    if isinstance(r, dict) and r.get("root") == "manager" and r.get("off") == 0xA8:
                        arena = str(r.get("name") or "") or None
                        arena_gid = r.get("gid")
                        break
            except Exception:
                pass
            build_info = getattr(probe, "_build", {}) or {}
            rec = TickRecorder(db_path)
            rec.add(raw)
            players = raw.get("players") or []
            recorded_side = int(players[0]["owner"]) if players and isinstance(players[0], dict) and players[0].get("owner") in (0, 1) else 0
            last_winner = None
            side_ok = _side_ok(raw)
            ended_clean = False
            end_streak = 0
            started = time.monotonic()
            print(f"[RECORD] Capturing battle (mode={raw.get('gameMode') or arena or '?'}, "
                  f"template={raw.get('modeTemplate') or '-'}, side={recorded_side})...", flush=True)
            while True:
                if max_seconds > 0 and time.monotonic() - started >= max_seconds:
                    print(f"[RECORD] Reached --max-seconds={max_seconds}; saving partial capture.", flush=True)
                    break
                try:
                    st = probe.observe()
                except Exception:
                    st = None
                if not isinstance(st, dict) or not st.get("ok"):
                    end_streak += 1
                    if end_streak >= 6:
                        break
                    time.sleep(0.15)
                    continue
                rec.add(st)
                if _side_ok(st):
                    side_ok, recorded_side = True, int(st["players"][0]["owner"])
                if st.get("ended"):
                    if isinstance(st.get("winner"), int):
                        last_winner = int(st["winner"])
                    end_streak += 1
                    crowns = st.get("crownsRaw") or (0, 0)
                    if end_streak >= 3 and (max(crowns) >= 3 or end_streak >= 10):
                        ended_clean = True
                        break
                else:
                    end_streak = 0
                time.sleep(0.05)
            mid = rec.finish(
                game="cr",
                arena=arena,
                arena_gid=arena_gid,
                recorded_side=recorded_side,
                recorded_by="human",
                winner=last_winner,
                game_version=build_info.get("version"),
                abi=build_info.get("abi"),
                reader="rootless",
                terminated=ended_clean,
            )
            if mid is not None:
                saved.append(mid)
                print(f"[RECORD] Saved battle #{mid} to {db_path} ({len(rec.ticks)} frames, {len(rec.plays)} taps)", flush=True)
                if not side_ok:
                    con = connect(db_path)
                    with con:
                        con.execute("UPDATE matches SET upload_after = '9999-12-31' WHERE id = ?", (mid,))
                    con.close()
                    print("[RECORD] Nothing proved which side was yours (a replay?): kept on this PC, never sent", flush=True)
                elif telemetry_url:
                    try:
                        import telemetry_uploader
                        telemetry_uploader.upload_match(db_path, mid, telemetry_url)
                    except Exception as err:
                        print(f"[TELEMETRY] Upload failed for #{mid}: {err}", flush=True)
    finally:
        probe.close()
    return saved


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("complete")
    s = sub.add_parser("show")
    s.add_argument("match_id", type=int)
    p = sub.add_parser("plays")
    p.add_argument("match_id", type=int)
    e = sub.add_parser("export")
    e.add_argument("match_id", type=int)
    e.add_argument("out")
    a = sub.add_parser("export-all")
    a.add_argument("folder")
    r = sub.add_parser("record")
    r.add_argument("--instance", type=int, default=None, help="MuMu instance index (default: auto)")
    r.add_argument("--matches", type=int, default=1, help="Number of battles to record (0 = unlimited)")
    r.add_argument("--max-seconds", type=float, default=0.0, help="Stop capture after N seconds (0 = full battle)")
    r.add_argument("--telemetry-url", default=None, help="Optional endpoint to upload each recorded match")
    args = ap.parse_args(argv)
    if args.cmd == "record":
        record_live(args.db, instance=args.instance, max_matches=args.matches,
                    max_seconds=args.max_seconds, telemetry_url=args.telemetry_url)
        return 0
    db = open_db(args.db)
    if args.cmd == "list":
        for m in matches(db):
            trophies = f"  trophies {m['trophies0']}-{m['trophies1']}" if m.get("trophies0") is not None else ""
            medals = f"  medals {m['medals0']}-{m['medals1']}" if m.get("medals0") is not None or m.get("medals1") is not None else ""
            decks = f"  decks {_deck_len(m.get('deck0'))}/{_deck_len(m.get('deck1'))}"
            up = "  [uploaded]" if m.get("uploaded_at") else ""
            mode_str = m.get("mode") or m.get("game_mode") or m.get("arena") or "?"
            print(f"#{m['id']}  {m['recorded_on']}  {mode_str}{trophies}{medals}{decks}  side {m['recorded_side']} = {m['recorded_by']}"
                  f"  winner {m['winner']}  crowns {m['crowns0']}-{m['crowns1']}  ticks {m['first_tick']}-{m['last_tick']}"
                  f"  frames {m['frames']} (missing {m['missing_ticks']})  plays {m['plays']}{up}")
    elif args.cmd == "show":
        row = db.execute("SELECT * FROM matches WHERE id = ?", (args.match_id,)).fetchone()
        if row is None:
            raise SystemExit(f"no battle {args.match_id}")
        m = dict(row)
        for k in ("deck0", "deck1"):
            if isinstance(m.get(k), str):
                try:
                    m[k] = json.loads(m[k])
                except ValueError:
                    pass
        print(json.dumps(m, indent=2))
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
