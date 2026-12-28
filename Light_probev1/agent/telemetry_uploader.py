"""Opt-in remote replay telemetry uploader for Light AI (reads directly from recordings/replays.db).

Privacy & gameplay safeguards:
  - Opt-in only: nothing is ever uploaded unless explicitly enabled by the user.
  - No exact timestamps: only YYYY-MM-DD date is stored or sent.
  - Public models only: AI matches whose checkpoint_sha256 is not in the public allowlist
    (model_catalog.CATALOG union optional /v1/public-models) are skipped completely —
    private model filenames and hashes are never sent.
  - Non-blocking & fault-tolerant: short 5s timeout, all errors swallowed by callers,
    and optional should_pause callback so bulk backfill never competes with live battles.

CLI usage:
    python agent/telemetry_uploader.py --url https://telemetry.ofthevalley.cc/v1/replays
    python agent/telemetry_uploader.py --url http://127.0.0.1:8787/v1/replays --match-id 3
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tick_recorder import DEFAULT_DB, connect  # noqa: E402

SCHEMA_VERSION = "light-replay-telemetry.v1"

_REMOTE_MODELS_CACHE: dict[str, tuple[float, set[str]]] = {}
_LOCAL_HASH_CACHE: dict[tuple[str, int, int], str] = {}
DEFAULT_MODELS_DIR = Path(__file__).resolve().parents[1] / "modele"


def _parse_json(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _build_opener() -> urllib.request.OpenerDirector:
    """Build a urllib opener that honors Windows registry proxies even when NO_PROXY is set in env."""
    proxies = urllib.request.getproxies_environment()
    if sys.platform == "win32" and "http" not in proxies and "https" not in proxies:
        try:
            reg = urllib.request.getproxies_registry()
            if reg:
                merged = dict(reg)
                merged.update(proxies)
                proxies = merged
        except Exception:
            pass
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))


def public_model_hashes(telemetry_url: str = "") -> set[str]:
    """Return lowercase SHA-256 hashes of all known public models (local catalog + optional remote sync)."""
    hashes: set[str] = set()
    try:
        import model_catalog as MC
        for entry in MC.CATALOG:
            h = str(entry.get("sha256") or "").strip().lower()
            if len(h) == 64:
                hashes.add(h)
    except Exception:
        pass
    if telemetry_url and telemetry_url.startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(telemetry_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        now = time.monotonic()
        cached = _REMOTE_MODELS_CACHE.get(origin)
        if cached and now - cached[0] < 3600.0:
            hashes.update(cached[1])
        else:
            remote_set: set[str] = set()
            try:
                req = urllib.request.Request(
                    f"{origin}/v1/public-models",
                    headers={"User-Agent": "LightAI-replay-telemetry/1"},
                )
                with _build_opener().open(req, timeout=2.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    for h in (data.get("sha256") or ()):
                        s = str(h).strip().lower()
                        if len(s) == 64:
                            remote_set.add(s)
            except Exception:
                pass
            _REMOTE_MODELS_CACHE[origin] = (now, remote_set)
            hashes.update(remote_set)
    return hashes


def infer_public_checkpoint(
    match: dict[str, Any],
    allowed_hashes: set[str],
    models_dir: str | Path | None = DEFAULT_MODELS_DIR,
) -> str | None:
    """For pre-telemetry AI matches without checkpoint_sha256, infer a public hash if unambiguous."""
    rec_by = str(match.get("recorded_by") or "")
    if not rec_by.startswith("ai:"):
        return None
    ck = str(match.get("checkpoint_sha256") or "").strip().lower()
    if ck:
        return ck if ck in allowed_hashes else None
    fname = rec_by[3:].strip()
    if not fname or "/" in fname or "\\" in fname:
        return None
    # 1. Exact filename match in model_catalog.CATALOG
    try:
        import model_catalog as MC
        for entry in MC.CATALOG:
            if str(entry.get("file") or "").lower() == fname.lower():
                h = str(entry.get("sha256") or "").strip().lower()
                if h and h in allowed_hashes:
                    return h
    except Exception:
        pass
    # 2. Local file in modele/ whose SHA-256 is in the public allowlist (never sends private models)
    if models_dir:
        cand = Path(models_dir) / fname
        if cand.is_file():
            try:
                st = cand.stat()
                key = (str(cand), int(st.st_size), int(st.st_mtime_ns))
                h = _LOCAL_HASH_CACHE.get(key)
                if h is None:
                    dig = hashlib.sha256()
                    with open(cand, "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            dig.update(chunk)
                    h = dig.hexdigest().lower()
                    _LOCAL_HASH_CACHE[key] = h
                if h in allowed_hashes:
                    return h
            except Exception:
                pass
    return None


def is_public_model_match(
    match: dict[str, Any],
    allowed_hashes: set[str],
    models_dir: str | Path | None = DEFAULT_MODELS_DIR,
) -> bool:
    """Return True if this match is allowed to upload (human or public catalog AI model)."""
    rec_by = str(match.get("recorded_by") or "")
    if not rec_by.startswith("ai:"):
        return True
    return infer_public_checkpoint(match, allowed_hashes, models_dir=models_dir) is not None


def build_payload(
    db: sqlite3.Connection,
    match_id: int,
    *,
    include_frames: bool = True,
) -> dict[str, Any]:
    """Build a self-contained JSON-serializable telemetry payload for one match from replays.db."""
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if row is None:
        raise ValueError(f"Match #{match_id} not found in database")
    match = dict(row)
    match.pop("uploaded_at", None)  # never send local upload timestamps
    match["deck0"] = _parse_json(match.get("deck0"))
    match["deck1"] = _parse_json(match.get("deck1"))
    plays = [
        dict(r)
        for r in db.execute(
            "SELECT side, kind, tap_tick, land_tick, card_id, card_name, deck_card_id,"
            " deck_slot, card_parameter, x, y, play_number, source_object_id, source"
            " FROM plays WHERE match_id = ? ORDER BY tap_tick, side",
            (match_id,),
        )
    ]
    payload: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "match": match,
        "plays": plays,
    }
    if include_frames:
        frow = db.execute("SELECT encoding, data FROM frames WHERE match_id = ?", (match_id,)).fetchone()
        if frow is not None and frow["data"]:
            payload["frames_encoding"] = frow["encoding"]
            payload["frames_b64"] = base64.b64encode(frow["data"]).decode("ascii")
    # Stable deduplication hash (independent of local autoincrement id).
    sig_src = json.dumps(
        {
            "recorded_on": match.get("recorded_on"),
            "game": match.get("game"),
            "mode": match.get("mode"),
            "game_mode": match.get("game_mode"),
            "trophies": [match.get("trophies0"), match.get("trophies1")],
            "medals": [match.get("medals0"), match.get("medals1")],
            "crowns": [match.get("crowns0"), match.get("crowns1")],
            "ticks": [match.get("first_tick"), match.get("last_tick"), match.get("frames")],
            "plays": len(plays),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    payload["replay_sha256"] = hashlib.sha256(sig_src).hexdigest()
    return payload


def _post_gzip_json(url: str, payload: dict[str, Any], *, timeout: float = 5.0, api_key: str = "") -> dict[str, Any]:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = gzip.compress(raw, compresslevel=6)
    headers = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "User-Agent": "LightAI-replay-telemetry/1",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with _build_opener().open(req, timeout=timeout) as resp:
        resp_body = resp.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(resp_body) if resp_body.strip() else {}
        except ValueError:
            data = {"raw": resp_body[:200]}
        return {"status": resp.status, "bytes_sent": len(body), "response": data}


def upload_match(
    db_path: str | Path,
    match_id: int,
    url: str,
    *,
    include_frames: bool = True,
    timeout: float = 5.0,
    api_key: str = "",
    public_only: bool = True,
    allowed_hashes: set[str] | None = None,
) -> dict[str, Any]:
    """Upload one match from replays.db and mark its date-only `uploaded_at` on success."""
    if not url or not url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid telemetry URL: {url!r}")
    db = connect(db_path)
    try:
        payload = build_payload(db, match_id, include_frames=include_frames)
        if public_only:
            hashes = allowed_hashes if allowed_hashes is not None else public_model_hashes(url)
            rec_by = str(payload["match"].get("recorded_by") or "")
            if rec_by.startswith("ai:"):
                had_ck = bool(str(payload["match"].get("checkpoint_sha256") or "").strip())
                inferred = infer_public_checkpoint(payload["match"], hashes)
                if not inferred:
                    with db:
                        db.execute("UPDATE matches SET uploaded_at = 'skipped:private' WHERE id = ?", (match_id,))
                    return {"ok": True, "match_id": match_id, "skipped": "private_model"}
                if not had_ck:
                    payload["match"]["checkpoint_sha256"] = inferred
                    payload["match"]["checkpoint_inferred"] = 1
        res = _post_gzip_json(url, payload, timeout=timeout, api_key=api_key)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with db:
            db.execute("UPDATE matches SET uploaded_at = ? WHERE id = ?", (today, match_id))
        return {"ok": True, "match_id": match_id, "uploaded_at": today, **res}
    finally:
        db.close()


def pending_match_ids(db_path: str | Path = DEFAULT_DB) -> list[int]:
    """Return all match IDs in replays.db that have not been uploaded (or skipped) yet."""
    path = Path(db_path)
    if not path.is_file():
        return []
    db = connect(path)
    try:
        return [int(r[0]) for r in db.execute("SELECT id FROM matches WHERE uploaded_at IS NULL ORDER BY id")]
    finally:
        db.close()


def upload_pending(
    db_path: str | Path,
    url: str,
    *,
    include_frames: bool = True,
    timeout: float = 5.0,
    api_key: str = "",
    public_only: bool = True,
    should_pause: Callable[[], bool] | None = None,
    pace_s: float = 0.25,
) -> dict[str, Any]:
    """Upload all pending matches in replays.db, yielding immediately if should_pause() returns True."""
    ids = pending_match_ids(db_path)
    allowed = public_model_hashes(url) if (public_only and ids) else set()
    uploaded: list[int] = []
    skipped: list[int] = []
    failed: list[dict[str, Any]] = []
    paused = False
    for idx, mid in enumerate(ids):
        if should_pause is not None and should_pause():
            paused = True
            break
        if idx > 0 and pace_s > 0:
            time.sleep(pace_s)
        try:
            res = upload_match(
                db_path, mid, url,
                include_frames=include_frames, timeout=timeout, api_key=api_key,
                public_only=public_only, allowed_hashes=allowed,
            )
            if res.get("skipped"):
                skipped.append(mid)
            else:
                uploaded.append(mid)
        except Exception as err:
            failed.append({"match_id": mid, "error": str(err)})
    return {"ok": len(failed) == 0, "total": len(ids), "uploaded": uploaded,
            "skipped": skipped, "failed": failed, "paused": paused}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="Path to replays.db")
    ap.add_argument("--url", required=True, help="Telemetry server endpoint (e.g. https://telemetry.ofthevalley.cc/v1/replays)")
    ap.add_argument("--match-id", type=int, default=None, help="Upload a single match id instead of all pending")
    ap.add_argument("--no-frames", action="store_true", help="Upload match metadata + plays only (omit tick frames)")
    ap.add_argument("--api-key", default="", help="Optional Bearer token")
    args = ap.parse_args(argv)
    if args.match_id is not None:
        res = upload_match(args.db, args.match_id, args.url, include_frames=not args.no_frames, api_key=args.api_key)
    else:
        res = upload_pending(args.db, args.url, include_frames=not args.no_frames, api_key=args.api_key)
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
