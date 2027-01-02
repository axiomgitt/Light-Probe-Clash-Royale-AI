"""Opt-in remote replay telemetry uploader for Light AI (reads directly from recordings/replays.db).

Privacy & gameplay safeguards:
  - Opt-in only: nothing is ever uploaded unless explicitly enabled by the user, and turning it off stops
    an upload already in progress.
  - No exact timestamps: only YYYY-MM-DD date is stored or sent.
  - Public models only: AI matches whose checkpoint_sha256 is not in the public allowlist
    (model_catalog.CATALOG union optional /v1/public-models) are skipped completely. SF-Net is never sent.
    Battles recorded before the hash was stored get it from the model file (see checkpoint_of).
  - Only the fields in MATCH_FIELDS, the plays and the frames leave the PC, and a battle whose frames hold an account
    or device field is refused. The model is sent under its catalog name, never the local file name.
  - HTTPS only (plain HTTP for localhost tests), redirects are not followed, answers are size-limited.
  - Non-blocking & fault-tolerant: short timeout, all errors swallowed by callers, and a should_pause
    callback so bulk backfill never competes with live battles.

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
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tick_recorder import DEFAULT_DB, connect  # noqa: E402

SCHEMA_VERSION = "light-replay-telemetry.v1"
USER_AGENT = "LightAI-replay-telemetry/1"
MODELS_DIR = Path(__file__).resolve().parents[1] / "modele"

MAX_BODY = 1_900_000                 # compressed upload, same limit as the server
MAX_FRAMES_JSON = 96 * 1024 * 1024   # decompressed frames (the longest real battle seen is 37 MB)
MIN_FRAMES = 20                      # the server refuses a battle with less than that
MAX_ANSWER = 256 * 1024              # bytes read from the server's answer

# The only columns that are sent. A column added to the database later stays on the PC until it is listed here.
MATCH_FIELDS = (
    "format", "recorded_on", "game", "arena", "arena_gid", "mode", "game_mode", "game_mode_gid",
    "mode_template", "mode_template_gid", "recorded_side", "recorded_by", "model_bridge", "checkpoint_sha256",
    "game_version", "abi", "reader", "app_version", "deck0", "deck1", "deck0_complete", "deck1_complete",
    "winner", "crowns0", "crowns1", "terminated", "trophies0", "trophies1", "medals0", "medals1",
    "sampling_mode", "confirmed_plays", "failed_plays", "avg_elixir", "inference_ms_median", "obs_ms_median",
    "humanized_touch", "first_tick", "last_tick", "frames", "missing_ticks", "plays",
)
# Must never be in the frames (tick_recorder.clean_frame removes them; this is the second lock).
PERSONAL_KEYS = (b'"accountId', b'"localAccountId', b'"attestation', b'"pid"', b'"playerName', b'"playerTag',
                 b'"clanName', b'"clanTag')
GENERIC_NAMES = frozenset({"model.onnx", "model.pt"})   # says nothing about which model it is
# SF-Net: never sent, whatever the server lists as public (TowerBench lists it). By name and by file.
PRIVATE_NAMES = ("sfnet",)
PRIVATE_HASHES = frozenset({"517176ed7949297c798b8bb8fd4b786d5758f0609899f2a92ce978139b77b500"})
RETRY_DAYS = 30                      # a battle the server refused is proposed again after that
LIST_TTL_S = 3600.0                  # the server's list of public models is asked again after that
LIST_RETRY_S = 300.0                 # or after that when it did not answer

_REMOTE_MODELS_CACHE: dict[str, tuple[float, set[str]]] = {}      # server -> (good until, hashes)
_FILE_HASHES: dict[tuple[str, int, int], str] = {}


class PersonalDataError(ValueError):
    """The recorded frames hold an account or device field: the battle is not sent."""


class Stopped(RuntimeError):
    """The option was switched off while this battle was being prepared."""


class RateLimited(RuntimeError):
    def __init__(self, wait_s: float) -> None:
        super().__init__(f"the server asks to wait {wait_s:.0f} s")
        self.wait_s = wait_s


def _parse_json(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def check_url(url: str) -> str:
    """HTTPS only; plain HTTP is accepted for this PC (tests). No user name or password in the address."""
    parts = urllib.parse.urlsplit(url or "")
    local = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if not parts.hostname or parts.username or parts.password or not (
            parts.scheme == "https" or (parts.scheme == "http" and local)):
        raise ValueError("Invalid telemetry URL: https:// is required")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None                       # urllib then raises HTTPError: a replay never follows a redirect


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
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _NoRedirect())


def catalog_models() -> dict[str, str]:
    """{sha256: file name} of the models Light offers for download."""
    try:
        import model_catalog as MC
        return {str(e["sha256"]).lower(): str(e["file"]) for e in MC.CATALOG if len(str(e.get("sha256") or "")) == 64}
    except Exception:
        return {}


def public_model_hashes(telemetry_url: str = "") -> set[str]:
    """Return lowercase SHA-256 hashes of all known public models (local catalog + optional remote sync)."""
    hashes = set(catalog_models())
    if telemetry_url:
        parsed = urllib.parse.urlsplit(check_url(telemetry_url))
        origin = f"{parsed.scheme}://{parsed.netloc}"
        now = time.monotonic()
        cached = _REMOTE_MODELS_CACHE.get(origin)
        if cached and now < cached[0]:
            hashes.update(cached[1])
        else:
            remote_set: set[str] = set(cached[1]) if cached else set()      # no answer: the last list stays
            keep = LIST_RETRY_S
            try:
                req = urllib.request.Request(f"{origin}/v1/public-models", headers={"User-Agent": USER_AGENT})
                with _build_opener().open(req, timeout=10.0) as resp:
                    data = json.loads(resp.read(MAX_ANSWER).decode("utf-8", errors="replace"))
                    remote_set = {s for s in (str(h).strip().lower() for h in data["sha256"])
                                  if re.fullmatch(r"[0-9a-f]{64}", s)}
                    keep = LIST_TTL_S
            except Exception:
                pass
            _REMOTE_MODELS_CACHE[origin] = (now + keep, remote_set)
            hashes.update(remote_set)
    return hashes - PRIVATE_HASHES


def _file_sha256(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _FILE_HASHES:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        _FILE_HASHES[key] = h.hexdigest()
    return _FILE_HASHES[key]


def checkpoint_of(match: dict[str, Any], models_dir: str | Path | None = None) -> str:
    """SHA-256 of the model that played. Battles recorded before it was stored: hash of the model file that has
    the recorded name (if it was already there that day), or the catalog's hash for that name when the file is gone.
    "" when it cannot be told: another model may have had that name."""
    ck = str(match.get("checkpoint_sha256") or "").strip().lower()
    rec_by = str(match.get("recorded_by") or "")
    if ck or not rec_by.startswith("ai:"):
        return ck
    name = rec_by[3:]
    if not name or Path(name).name != name or name.lower() in GENERIC_NAMES:
        return ""
    try:
        path = Path(models_dir or MODELS_DIR) / name
        if path.is_file():
            if datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d") > str(match.get("recorded_on") or ""):
                return ""
            return _file_sha256(path)
    except (OSError, ValueError, OverflowError):
        return ""
    return next((h for h, f in catalog_models().items() if f == name), "")


def is_public_model_match(match: dict[str, Any], allowed_hashes: set[str],
                          models_dir: str | Path | None = None) -> bool:
    """Return True if this match is allowed to upload (human or public catalog AI model)."""
    rec_by = str(match.get("recorded_by") or "")
    names = re.sub(r"[^a-z0-9|]", "", f"{rec_by}|{match.get('model_bridge') or ''}".lower())     # "SF-Net" too
    if any(n in names for n in PRIVATE_NAMES) or str(match.get("checkpoint_sha256") or "").lower() in PRIVATE_HASHES:
        return False
    if rec_by == "human":
        return True
    if not rec_by.startswith("ai:"):
        return False
    ck = checkpoint_of(match, models_dir)
    return bool(ck) and ck in allowed_hashes and ck not in PRIVATE_HASHES


def _check_frames(data: bytes) -> None:
    dec = zlib.decompressobj()
    raw = dec.decompress(data, MAX_FRAMES_JSON)
    if dec.unconsumed_tail:
        raise ValueError("frames too large")
    if any(key in raw for key in PERSONAL_KEYS):
        raise PersonalDataError("frames hold an account or device field")


def build_payload(
    db: sqlite3.Connection,
    match_id: int,
    *,
    include_frames: bool = True,
    models_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build a self-contained JSON-serializable telemetry payload for one match from replays.db."""
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if row is None:
        raise ValueError(f"Match #{match_id} not found in database")
    stored = dict(row)
    match = {k: stored.get(k) for k in MATCH_FIELDS}
    match["deck0"] = _parse_json(match.get("deck0"))
    match["deck1"] = _parse_json(match.get("deck1"))
    if str(match.get("recorded_by") or "").startswith("ai:"):
        ck = checkpoint_of(stored, models_dir)
        if ck and not stored.get("checkpoint_sha256"):
            match["checkpoint_inferred"] = 1        # from the file name, not written during the battle
        match["checkpoint_sha256"] = ck or None
        match["recorded_by"] = "ai:" + (catalog_models().get(ck) or f"model-{ck[:12]}")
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
            _check_frames(frow["data"])
            payload["frames_encoding"] = frow["encoding"]
            payload["frames_b64"] = base64.b64encode(frow["data"]).decode("ascii")
    # Same battle = same id, whatever its local number. The server works it out again from the frames.
    sig_src = payload.get("frames_b64") or json.dumps([match, plays], sort_keys=True, separators=(",", ":"))
    payload["replay_sha256"] = hashlib.sha256(sig_src.encode("utf-8")).hexdigest()
    return payload


def _post_gzip_json(url: str, payload: dict[str, Any], *, timeout: float | None = None, api_key: str = "",
                    allowed: Callable[[], bool] | None = None) -> dict[str, Any]:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = gzip.compress(raw, compresslevel=6)
    if len(body) > MAX_BODY:
        raise ValueError("battle too large to upload")
    headers = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "User-Agent": USER_AGENT,
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(check_url(url), data=body, headers=headers, method="POST")
    if timeout is None:
        timeout = max(20.0, len(body) / 30_000)          # a long battle on a slow connection
    if allowed is not None and not allowed():            # asked again at the last moment
        raise Stopped("sharing is off")
    try:
        with _build_opener().open(req, timeout=timeout) as resp:
            resp_body = resp.read(MAX_ANSWER).decode("utf-8", errors="replace")
            try:
                data = json.loads(resp_body)
            except ValueError:
                data = None
            if not isinstance(data, dict) or data.get("ok") is not True:
                raise OSError("this address does not answer like the replay server")      # still to send
            return {"status": resp.status, "bytes_sent": len(body), "response": data}
    except urllib.error.HTTPError as err:
        with err:
            if err.code == 429:
                try:
                    wait = float(err.headers.get("Retry-After") or 60)
                except ValueError:
                    wait = 60.0
                raise RateLimited(max(1.0, min(600.0, wait))) from None
            raise


def upload_match(
    db_path: str | Path,
    match_id: int,
    url: str,
    *,
    include_frames: bool = True,
    timeout: float | None = None,
    api_key: str = "",
    public_only: bool = True,
    allowed: Callable[[], bool] | None = None,
    allowed_hashes: set[str] | None = None,
    models_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Upload one match from replays.db and mark its date-only `uploaded_at` on success."""
    check_url(url)
    if allowed is not None and not allowed():
        raise Stopped("sharing is off")
    db = connect(db_path)
    try:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT recorded_on, recorded_by, model_bridge, checkpoint_sha256, frames, uploaded_at FROM matches WHERE id = ?",
                         (match_id,)).fetchone()
        if row is not None and row["uploaded_at"]:       # the bridge or the app sent it in the meantime
            return {"ok": True, "match_id": match_id, "skipped": "already_sent"}
        if public_only:
            hashes = allowed_hashes if allowed_hashes is not None else public_model_hashes(url)
            if row is not None and not is_public_model_match(dict(row), hashes, models_dir):
                # Not written in the database: the model may become public later.
                return {"ok": True, "match_id": match_id, "skipped": "private_model"}
            if row is not None and row["frames"] is not None and row["frames"] < MIN_FRAMES:
                return {"ok": True, "match_id": match_id, "skipped": "too_short"}
        payload = build_payload(db, match_id, include_frames=include_frames, models_dir=models_dir)
        res = _post_gzip_json(url, payload, timeout=timeout, api_key=api_key, allowed=allowed)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with db:
            db.execute("UPDATE matches SET uploaded_at = ? WHERE id = ?", (today, match_id))
        return {"ok": True, "match_id": match_id, "uploaded_at": today, **res}
    finally:
        db.close()


def pending_match_ids(db_path: str | Path = DEFAULT_DB) -> list[int]:
    """Match IDs still to send. The ones that failed before come last, so they never block the others."""
    path = Path(db_path)
    if not path.is_file():
        return []
    db = connect(path)
    try:
        return [int(r[0]) for r in db.execute(
            "SELECT id FROM matches WHERE uploaded_at IS NULL AND (upload_after IS NULL OR upload_after <= ?)"
            " ORDER BY COALESCE(upload_tries, 0), id", (datetime.now(timezone.utc).strftime("%Y-%m-%d"),))]
    finally:
        db.close()


def _note_failure(db_path: str | Path, match_id: int, refused: bool) -> None:
    """Remember a failed battle: tried after the others, or not before a month when the server refused it."""
    later = (datetime.now(timezone.utc) + timedelta(days=RETRY_DAYS)).strftime("%Y-%m-%d") if refused else None
    try:
        db = connect(db_path)
        try:
            with db:
                db.execute("UPDATE matches SET upload_tries = COALESCE(upload_tries, 0) + 1, upload_after = ? WHERE id = ?",
                           (later, match_id))
        finally:
            db.close()
    except sqlite3.Error:
        pass                              # the file is busy: only this note is lost


def _wait(seconds: float, should_pause: Callable[[], bool] | None) -> bool:
    """Wait; False as soon as should_pause() says to stop."""
    end = time.monotonic() + seconds
    while True:
        if should_pause is not None and should_pause():
            return False
        left = end - time.monotonic()
        if left <= 0:
            return True
        time.sleep(min(0.5, left))


def upload_pending(
    db_path: str | Path,
    url: str,
    *,
    include_frames: bool = True,
    timeout: float | None = None,
    api_key: str = "",
    public_only: bool = True,
    should_pause: Callable[[], bool] | None = None,
    pace_s: float = 2.5,
    max_waits: int = 60,
    models_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Upload all pending matches in replays.db, yielding immediately if should_pause() returns True.

    When the server says "too many" (429) it waits and sends the same battle again, so old battles all get
    through. Three network failures in a row end the run: the rest stays pending for the next time, and the battles
    that failed go to the end of the line. A server that is closed, full or moved ends it at once."""
    ids = pending_match_ids(db_path)
    allowed = public_model_hashes(url) if (public_only and ids) else set()
    uploaded: list[int] = []
    skipped: list[int] = []
    failed: list[dict[str, Any]] = []
    paused = False
    waits = down = 0
    todo = list(reversed(ids))
    sent = False
    while todo:
        if not _wait(pace_s if sent else 0.0, should_pause):
            paused = True
            break
        mid = todo.pop()
        sent = False
        try:
            res = upload_match(
                db_path, mid, url,
                include_frames=include_frames, timeout=timeout, api_key=api_key,
                public_only=public_only, allowed_hashes=allowed, models_dir=models_dir,
                allowed=(lambda: not should_pause()) if should_pause is not None else None,
            )
            down = 0
            if res.get("skipped"):
                skipped.append(mid)
            else:
                uploaded.append(mid)
                sent = True
        except Stopped:
            paused = True
            break
        except RateLimited as err:
            waits += 1
            if waits > max_waits:
                failed.append({"match_id": mid, "error": str(err)})
                break
            todo.append(mid)
            if not _wait(err.wait_s, should_pause):
                paused = True
                break
        except Exception as err:
            sent = True
            failed.append({"match_id": mid, "error": str(err)})
            code = err.code if isinstance(err, urllib.error.HTTPError) else 0
            if code in (301, 302, 303, 307, 308, 401, 403, 404, 405, 507):             # the server itself, not this battle
                break
            _note_failure(db_path, mid, refused=code in (400, 413, 415, 422) or isinstance(err, ValueError))
            answered = 0 < code < 500
            down = down + 1 if isinstance(err, OSError) and not answered else 0
            if down >= 3:
                break
    return {"ok": len(failed) == 0, "total": len(ids), "uploaded": uploaded,
            "skipped": skipped, "failed": failed, "paused": paused}


def off_mark(prefs_path: str | Path) -> Path:
    """This file means "no" when the settings file could not be written (open in another program)."""
    return Path(prefs_path).with_name("telemetry_off.flag")


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


# Where every Light AI up to 1.6.4 sent the battles. Those versions wrote down a "yes" without the name of a server:
# such a yes was given for this one, and for no other.
FIRST_HOST = "telemetry.ofthevalley.cc"


def yes_host(app: object) -> str:
    """The server a saved "yes" to sharing was given for."""
    host = app.get("telemetry_host") if isinstance(app, dict) else None
    return host if isinstance(host, str) and host else FIRST_HOST


def still_allowed(prefs_path: str | Path, url: str = "") -> bool:
    """False once sharing is off in the app (the bridge keeps the options it was started with).
    With `url`: also False when the player said yes for another server than this one."""
    path = Path(prefs_path)
    if off_mark(path).exists():
        return False
    if not path.is_file():
        return True                         # bridge used without the app, with --telemetry-url given by hand
    try:
        app = json.loads(path.read_text("utf-8")).get("app")
        return (isinstance(app, dict) and app.get("telemetry") is True
                and (not url or (host_of(url) != "" and yes_host(app) == host_of(url))))
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="Path to replays.db")
    ap.add_argument("--url", required=True, help="Telemetry server endpoint (e.g. https://telemetry.ofthevalley.cc/v1/replays)")
    ap.add_argument("--match-id", type=int, default=None, help="Upload a single match id instead of all pending")
    ap.add_argument("--api-key", default="", help="Optional Bearer token")
    args = ap.parse_args(argv)
    if args.match_id is not None:
        res = upload_match(args.db, args.match_id, args.url, api_key=args.api_key)
    else:
        res = upload_pending(args.db, args.url, api_key=args.api_key)
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
