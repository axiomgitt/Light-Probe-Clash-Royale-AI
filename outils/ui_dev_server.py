"""Serve the Light AI page (agent/ui) on localhost, wired to the real app code, for fast UI work.

    python outils/ui_dev_server.py [--port 8780]   ->  open http://127.0.0.1:8780/

The page is the same index.html the app shows. Its calls to Python (window.pywebview.api.X(...))
go over HTTP to a real light_app.Api, so buttons act on the real modele/ folder and settings.
Page edits: just reload the browser. Python edits: restart this server.
Close Light AI first: both use the same settings file. Window-only actions (file dialogs,
the RoyaleAPI window, compact mode resizing) do nothing or fail here; use the .exe for those.
Listens on 127.0.0.1 only.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AGENT = Path(__file__).resolve().parents[1] / "agent"
UI = AGENT / "ui"
sys.path.insert(0, str(AGENT))

SHIM = """<script>
/* dev server: stands in for pywebview, sends every api call to the Python dev server */
window.pywebview={api:new Proxy({},{get:(_,name)=>typeof name!=="string"||name==="then"?undefined:
  async(...args)=>{const r=await fetch("/api/"+name,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(args)});
    const j=await r.json();if(!r.ok)throw new Error(j&&j.error||("HTTP "+r.status));return j}})};
</script>
"""


def make_handler(api):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep the console for errors only
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _local(self) -> bool:  # another web site must not be able to drive the app through this port
            host = self.headers.get("Host", "")
            ok = host.rsplit(":", 1)[0] in ("127.0.0.1", "localhost") \
                and self.headers.get("Origin") in (None, "http://" + host)
            if not ok:
                self._send(403, b'{"error":"local page only"}', "application/json")
            return ok

        def do_GET(self):
            if not self._local():
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                html = (UI / "index.html").read_text("utf-8")
                i = html.find("<script")  # the shim must exist before the page's own script runs
                html = html[:i] + SHIM + html[i:] if i >= 0 else SHIM + html
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            f = (UI / path.lstrip("/")).resolve()
            if UI.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")

        def do_POST(self):
            if not self._local():
                return
            name = self.path.split("?", 1)[0].removeprefix("/api/")
            fn = getattr(api, name, None)
            if name.startswith("_") or not callable(fn):
                return self._send(404, b'{"error":"no such api call"}', "application/json")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                args = json.loads(self.rfile.read(n) or b"[]")
                out = fn(*args)
                body = json.dumps(out, default=str).encode("utf-8")
                return self._send(200, body, "application/json")
            except Exception as err:
                traceback.print_exc()
                return self._send(500, json.dumps({"error": str(err)}).encode("utf-8"), "application/json")
    return H


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8780)
    a = ap.parse_args()
    import light_app
    light_app.Api._set_overlay = lambda self, *a: None  # no overlay window in the browser
    api = light_app.Api()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(api))
    print(f"Light AI UI dev server: http://127.0.0.1:{a.port}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
