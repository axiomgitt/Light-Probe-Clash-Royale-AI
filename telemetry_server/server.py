"""Lightweight stdlib-only local receiver for Light AI opt-in replay telemetry. FOR TESTS ON THIS PC ONLY:
it has no password and no upload limit, so it refuses to listen on the network. Online: cloudflare_worker/.

Endpoints:
    POST /v1/replays   Accepts gzipped or plain JSON from agent/telemetry_uploader.py.
                       Saves full replay to <data_dir>/matches/<replay_sha256>.json.gz
                       and appends a compact summary row to <data_dir>/index.jsonl.
    GET  /health       Returns {"ok": true}.
    GET  /v1/stats     Returns received count and mode/model breakdown.

Usage:
    python telemetry_server/server.py --port 8787 --data-dir telemetry_data
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import zlib
import threading
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


MAX_BODY = 2 * 1024 * 1024
MAX_JSON = 16 * 1024 * 1024


def _gunzip(body: bytes) -> bytes:
    dec = zlib.decompressobj(31)
    out = dec.decompress(body, MAX_JSON)
    if dec.unconsumed_tail:
        raise ValueError("payload too large")
    return out


class ReplayStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir)
        self.matches_dir = self.root / "matches"
        self.matches_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.jsonl"
        self._lock = threading.Lock()

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        match = payload.get("match")
        if not isinstance(match, dict):
            raise ValueError("Missing 'match' object in payload")
        if not isinstance(payload.get("plays") or [], list):
            raise ValueError("Invalid 'plays' list in payload")
        safe_sha = hashlib.sha256(str(payload.get("frames_b64") or json.dumps(payload, sort_keys=True)).encode()).hexdigest()
        out_path = self.matches_dir / f"{safe_sha}.json.gz"
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        with self._lock:
            duplicate = out_path.exists()
            if not duplicate:
                out_path.write_bytes(gzip.compress(raw, compresslevel=6))
                summary = {
                    "received_on": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    "replay_sha256": safe_sha,
                    "recorded_on": match.get("recorded_on"),
                    "game": match.get("game"),
                    "arena": match.get("arena"),
                    "arena_gid": match.get("arena_gid"),
                    "mode": match.get("mode"),
                    "game_mode": match.get("game_mode"),
                    "game_mode_gid": match.get("game_mode_gid"),
                    "mode_template": match.get("mode_template"),
                    "mode_template_gid": match.get("mode_template_gid"),
                    "trophies0": match.get("trophies0"),
                    "trophies1": match.get("trophies1"),
                    "medals0": match.get("medals0"),
                    "medals1": match.get("medals1"),
                    "deck0_complete": match.get("deck0_complete"),
                    "deck1_complete": match.get("deck1_complete"),
                    "winner": match.get("winner"),
                    "crowns0": match.get("crowns0"),
                    "crowns1": match.get("crowns1"),
                    "terminated": match.get("terminated"),
                    "recorded_side": match.get("recorded_side"),
                    "recorded_by": match.get("recorded_by"),
                    "model_bridge": match.get("model_bridge"),
                    "checkpoint_sha256": match.get("checkpoint_sha256"),
                    "game_version": match.get("game_version"),
                    "abi": match.get("abi"),
                    "reader": match.get("reader"),
                    "app_version": match.get("app_version"),
                    "sampling_mode": match.get("sampling_mode"),
                    "confirmed_plays": match.get("confirmed_plays"),
                    "failed_plays": match.get("failed_plays"),
                    "avg_elixir": match.get("avg_elixir"),
                    "inference_ms_median": match.get("inference_ms_median"),
                    "obs_ms_median": match.get("obs_ms_median"),
                    "humanized_touch": match.get("humanized_touch"),
                    "plays": len(payload.get("plays") or ()),
                    "has_frames": bool(payload.get("frames_b64")),
                }
                with self.index_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(summary, separators=(",", ":")) + "\n")
        return {"ok": True, "id": safe_sha, "duplicate": duplicate}

    def stats(self) -> dict[str, Any]:
        modes: Counter[str] = Counter()
        models: Counter[str] = Counter()
        total = 0
        if self.index_path.is_file():
            for line in self.index_path.read_text("utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                total += 1
                modes[str(row.get("mode") or row.get("game_mode") or "unknown")] += 1
                models[str(row.get("recorded_by") or "unknown")] += 1
        return {"ok": True, "total_replays": total, "by_mode": dict(modes), "by_model": dict(models)}


def make_handler(store: ReplayStore):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"ok": True})
            elif self.path == "/v1/stats":
                self._send(200, store.stats())
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/v1/replays":
                self._send(404, {"ok": False, "error": "not found"})
                return
            if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                self._send(415, {"ok": False, "error": "JSON only"})     # a web page cannot send this type here
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0 or length > MAX_BODY:
                    self._send(413, {"ok": False, "error": "invalid payload size"})
                    return
                body = self.rfile.read(length)
                if (self.headers.get("Content-Encoding") or "").lower() == "gzip":
                    body = _gunzip(body)
                payload = json.loads(body.decode("utf-8"))
                res = store.save(payload)
                self._send(200, res)
            except Exception as err:
                self._send(400, {"ok": False, "error": str(err)})

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    return Handler


def create_server(host: str = "127.0.0.1", port: int = 8787, data_dir: str | Path = "telemetry_data") -> ThreadingHTTPServer:
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("this test server only listens on this PC (127.0.0.1)")
    store = ReplayStore(data_dir)
    return ThreadingHTTPServer((host, port), make_handler(store))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--data-dir", default="telemetry_data")
    args = ap.parse_args(argv)
    srv = create_server(args.host, args.port, args.data_dir)
    print(f"[TELEMETRY-SERVER] Listening on http://{args.host}:{args.port}/v1/replays (dir={args.data_dir})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
