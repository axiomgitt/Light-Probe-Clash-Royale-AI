"""Light AI on the phone: the same page, served to the local network and to Tailscale, with a key.

Off until the player switches it on (Setup & settings > Phone). Who can use it:
- only devices of a private network or of Tailscale; an address of the Internet is refused, even through an open router port;
- only with the key (typed, or inside the QR code). A new key disconnects every phone;
- only the calls of READ and ACT below. What opens a window or a folder on the PC, or updates Light AI, is not among them.
The local network is plain HTTP (no certificate for a home address); Tailscale encrypts by itself.
"""
from __future__ import annotations

import ctypes
import hmac
import ipaddress
import json
import mimetypes
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import phone_qr

PORT = 8790
COOKIE = "light_phone"
KEY_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"          # no 0/O, 1/I/L
READ = {"init", "poll", "settings", "models", "model_catalog", "download_status", "copied_decks", "rapi_decks",
        "parse_deck", "history", "ui_error", "card_pictures", "own_cards"}
ACT = {"set_world", "set_cfg", "select_model", "toggle_ai", "stop_after_match", "prepare_probe", "test_adb", "check_setup",
       "test_emote", "test_rating_read", "copy_deck", "load_rapi_decks", "download_model", "cancel_download", "uninstall_model"}
PC_ONLY_CFG = {"phone_on", "phone_touch", "adb", "port", "compact", "top", "auto_update"}      # settings of the PC itself
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
HOME = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8")]
BODY_MAX = 64 * 1024
TRIES, TRIES_ALL, WAIT_S = 5, 60, 60.0                 # wrong keys: per device, for all of them together, then a pause


def new_key() -> str:
    return "".join(secrets.choice(KEY_CHARS) for _ in range(8))


def clean_key(text) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())[:32]


def allowed_address(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and (a in TAILSCALE or any(a in n for n in HOME))


def allowed_host(host: str) -> bool:
    """The name typed in the browser: an address of ours, or this PC's name. Another site's name pointed at us is refused."""
    name = host.rsplit(":", 1)[0].lower() if ":" in host else host.lower()
    return allowed_address(name) or name.endswith((".ts.net", ".local")) or bool(re.fullmatch(r"[a-z0-9-]+", name))


def addresses() -> dict[str, str]:
    """{"home": the address on the local network, "tailscale": ...}; a missing one is not connected."""
    found, out = [], {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))                # sends nothing: only asks Windows which network it would use
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    for ip in found:
        a = ipaddress.ip_address(ip)
        if a in TAILSCALE:
            out.setdefault("tailscale", ip)
        elif allowed_address(ip) and not a.is_loopback and not a.is_link_local:
            out.setdefault("home", ip)
    return out


class Screen:
    """The pictures of MuMu: starts phone_screen.py when someone watches, stops it when nobody does."""
    IDLE_S = 20.0

    def __init__(self, command) -> None:
        self._command = command                        # () -> (args, options of Popen)
        self._cond = threading.Condition()
        self._proc: subprocess.Popen | None = None
        self._pic, self._seq, self._error, self._asked = b"", 0, "", 0.0
        self._watched = ("", 0.0)                      # the last quality asked of the program, and when
        self._closed = False

    def _start_locked(self) -> None:
        if self._closed or (self._proc is not None and self._proc.poll() is None):
            return
        args, options = self._command()
        self._pic, self._error, self._watched = b"", "", ("", 0.0)
        self._proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options)
        threading.Thread(target=self._read, args=(self._proc,), name="phone-screen", daemon=True).start()
        threading.Thread(target=self._idle, args=(self._proc,), name="phone-screen-idle", daemon=True).start()

    def _read(self, proc) -> None:
        try:
            while True:
                head = proc.stdout.read(5)
                if len(head) < 5:
                    break
                size = struct.unpack(">I", head[1:])[0]
                data = proc.stdout.read(size)
                if len(data) < size:
                    break
                with self._cond:
                    if proc is not self._proc:
                        break
                    if head[:1] == b"J":
                        self._pic, self._error = data, ""
                        self._seq += 1
                    else:
                        self._error = data.decode("utf-8", "replace")
                    self._cond.notify_all()
        except (OSError, ValueError):
            pass
        with self._cond:
            if proc is self._proc:
                self._error = self._error or "MuMu is not open"
                self._pic = b""
                self._cond.notify_all()

    def _idle(self, proc) -> None:
        while proc.poll() is None:
            time.sleep(1.0)
            with self._cond:
                idle = time.monotonic() - self._asked > self.IDLE_S
            if idle:
                self._end(proc)

    def _order(self, order: dict) -> bool:
        proc = self._proc
        try:
            proc.stdin.write(json.dumps(order).encode("utf-8") + b"\n")
            proc.stdin.flush()
            return True
        except (OSError, ValueError, AttributeError):
            return False

    def _watch_locked(self, quality: str) -> None:
        now = time.monotonic()
        if self._watched[0] != quality or now - self._watched[1] > 0.5:      # not once per picture
            self._watched = (quality, now)
            self._order({"c": "watch", "q": quality})

    def next(self, after: int, quality: str, wait: float = 4.0) -> tuple[int, bytes, str]:
        """The newest picture once it is not number `after`: (number, JPEG, "") or (after, b"", why)."""
        with self._cond:
            self._asked = time.monotonic()
            self._start_locked()
            self._watch_locked(quality)
            self._cond.wait_for(lambda: self._closed or self._error or (self._pic and self._seq > after), wait / 2)
            if not (self._closed or self._error or (self._pic and self._seq > after)):
                self._watch_locked(quality)
                self._cond.wait_for(lambda: self._closed or self._error or (self._pic and self._seq > after), wait / 2)
            if self._pic and self._seq > after:
                return self._seq, self._pic, ""
            return after, b"", self._error

    def touch(self, events: list) -> bool:
        with self._cond:
            alive = self._proc is not None and self._proc.poll() is None
            return alive and self._order({"c": "touch", "e": events})

    @staticmethod
    def _end(proc) -> None:
        try:
            proc.stdin.close()                         # it lifts the finger and closes by itself
        except (OSError, ValueError):
            pass
        try:
            proc.wait(3.0)
        except subprocess.TimeoutExpired:
            proc.kill()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            proc = self._proc
            self._cond.notify_all()
        if proc is not None and proc.poll() is None:
            self._end(proc)


class Guard:
    """The key, and a pause after too many wrong ones."""

    def __init__(self, key: str, secret: str, clock=time.monotonic) -> None:
        self.key, self.secret, self._clock = clean_key(key), secret, clock
        self._bad: list[tuple[float, str]] = []
        self._lock = threading.Lock()

    def wait_s(self, ip: str) -> int:
        with self._lock:
            now = self._clock()
            self._bad = [b for b in self._bad if now - b[0] < WAIT_S]
            mine = [t for t, who in self._bad if who == ip]
            if len(mine) >= TRIES:
                return max(1, int(WAIT_S - (now - mine[-TRIES])))
            return int(WAIT_S) if len(self._bad) >= TRIES_ALL else 0

    def enter(self, ip: str, key) -> bool:
        if len(self.key) >= 8 and hmac.compare_digest(clean_key(key).encode(), self.key.encode()):
            return True
        with self._lock:
            self._bad.append((self._clock(), ip))
        return False

    def knows(self, cookies: str) -> bool:
        m = re.search(rf"(?:^|;\s*){COOKIE}=([\w-]+)", cookies or "")
        return bool(m and self.secret and hmac.compare_digest(m[1].encode(), self.secret.encode()))


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False                        # Windows would let another program take the same port

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def verify_request(self, request, client_address) -> bool:
        return allowed_address(client_address[0])

    def handle_error(self, request, client_address) -> None:
        pass                                           # a phone that leaves the network in the middle of an answer


class PhoneServer:
    def __init__(self, api, ui: Path, key: str, secret: str, screen_command, log=lambda text, tag: None,
                 port: int = PORT, host: str = "0.0.0.0") -> None:
        self.api, self.ui, self.guard, self.log = api, Path(ui).resolve(), Guard(key, secret), log
        self.screen = Screen(screen_command)
        self._seen: dict[str, float] = {}
        self.http = None
        for p in range(port, port + 10) if port else (0,):
            try:
                self.http = _Server((host, p), self._handler())
                break
            except OSError as err:
                last = err
        if self.http is None:
            raise OSError(f"no free port from {port} to {port + 9}: {last}")
        self.port = self.http.server_address[1]
        threading.Thread(target=self._run, name="phone-server", daemon=True).start()

    def _run(self) -> None:
        if sys.platform == "win32":                    # the PC stays awake while the phone page is on; ends with this thread
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        self.http.serve_forever(poll_interval=0.3)

    def close(self) -> None:
        self.guard.secret = ""                         # connections still open get no answer from now on
        self.http.shutdown()
        self.http.server_close()
        self.screen.close()

    def phones(self) -> int:
        now = time.monotonic()
        self._seen = {ip: t for ip, t in list(self._seen.items()) if now - t < 10}
        return len(self._seen)

    # ------------------------------------------------------------------ the calls of the page
    def call(self, name: str, args: list) -> object:
        if name == "set_cfg" and (not args or args[0] in PC_ONLY_CFG):
            return {"ok": False}
        out = getattr(self.api, name)(*args)
        if name in ("init", "poll") and isinstance(out, dict):
            out = {**out, "update": {"state": "none"}}      # Light AI is updated from the PC
        return out

    def page(self) -> bytes:
        html = (self.ui / "index.html").read_text("utf-8")
        head = ('<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
                '<meta name="theme-color" content="#0a0c10"><meta name="mobile-web-app-capable" content="yes">'
                '<meta name="apple-mobile-web-app-capable" content="yes">'
                '<link rel="icon" href="assets/light_logo.jpg"><link rel="apple-touch-icon" href="assets/light_logo.jpg">'
                '<link rel="stylesheet" href="phone.css">')
        html = html.replace("</head>", head + "</head>", 1)
        mark = '<script src="i18n.js"></script>'
        body = (self.ui / "phone.html").read_text("utf-8") + '<script src="phone.js"></script>\n'
        assert mark in html
        return html.replace(mark, body + mark, 1).encode("utf-8")

    def _handler(self):
        srv = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version, sys_version = "LightAI", ""
            timeout = 30
            disable_nagle_algorithm = True

            def log_message(self, fmt, *args):
                pass

            def parse_request(self) -> bool:
                ok = super().parse_request()
                if not srv.guard.secret:                # closed: this connection too, so the phone looks for the page again
                    self.close_connection, ok = True, False
                return ok

            def _send(self, code: int, body: bytes = b"", ctype: str = "application/json", **headers) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, code: int, data, **headers) -> None:
                self._send(code, json.dumps(data, default=str).encode("utf-8"), **headers)

            def _refuse(self, code: int, why: str) -> None:
                self.close_connection = True           # a body that was not read must not be taken for the next request
                self._json(code, {"error": why})

            def _inside(self) -> bool:
                if not srv.guard.knows(self.headers.get("Cookie", "")):
                    return False
                srv._seen[self.client_address[0]] = time.monotonic()
                return True

            def do_GET(self):
                if not allowed_host(self.headers.get("Host", "")):
                    return self._refuse(403, "unknown address")
                url = urlsplit(self.path)
                if url.path in ("/", "/index.html"):
                    if self._inside():
                        return self._send(200, srv.page(), "text/html; charset=utf-8")
                    html = (srv.ui / "phone_login.html").read_text("utf-8")
                    lang = str(srv.api._cfg.get("lang", "en"))
                    return self._send(200, html.replace('data-lang="en"', f'data-lang="{lang}"').encode("utf-8"),
                                      "text/html; charset=utf-8")
                if url.path == "/screen":
                    if not self._inside():
                        return self._refuse(401, "key")
                    q = parse_qs(url.query)
                    after = q.get("after", ["0"])[0]
                    n, pic, why = srv.screen.next(int(after) if after.isdigit() else 0, q.get("q", ["normal"])[0][:10])
                    if pic:
                        return self._send(200, pic, "image/jpeg", X_Number=str(n))
                    return self._json(503, {"error": why}) if why else self._send(204)
                f = (srv.ui / url.path.lstrip("/")).resolve()
                if srv.ui not in f.parents or not f.is_file() or f.suffix == ".html":
                    return self._send(404, b"{}")
                return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")

            do_HEAD = do_GET

            def do_POST(self):
                host, ip = self.headers.get("Host", ""), self.client_address[0]
                if not allowed_host(host) or self.headers.get("Origin") != "http://" + host:
                    return self._refuse(403, "unknown address")        # another site must not act through this phone
                size = self.headers.get("Content-Length", "")
                if not size.isdigit() or int(size) > BODY_MAX:
                    return self._refuse(413, "too long")
                raw, path = self.rfile.read(int(size)), urlsplit(self.path).path
                try:
                    args = json.loads(raw or b"[]")
                except ValueError:
                    return self._refuse(400, "not JSON")
                if path == "/enter":
                    wait = srv.guard.wait_s(ip)
                    if wait:
                        return self._json(429, {"wait": wait})
                    if not srv.guard.enter(ip, args.get("key") if isinstance(args, dict) else ""):
                        srv.log(f"Phone page: wrong key from {ip}.", "warn")
                        return self._json(403, {"error": "wrong key"})
                    srv.log(f"Phone connected: {ip}.", "ok")
                    return self._json(200, {"ok": True}, Set_Cookie=f"{COOKIE}={srv.guard.secret}; Path=/; HttpOnly; "
                                                                    "SameSite=Lax; Max-Age=7776000")
                if not self._inside():
                    return self._refuse(401, "key")
                if not isinstance(args, list) or len(args) > 200:
                    return self._refuse(400, "not a list")
                if path == "/touch":
                    if not srv.api._cfg.get("phone_touch"):
                        return self._json(403, {"error": "touch off"})
                    ok = all(isinstance(e, list) and len(e) == 4 and e[0] in ("down", "move", "up")
                             and all(type(v) in (int, float) for v in e[1:]) for e in args)
                    return self._json(200, {"ok": srv.screen.touch(args)}) if ok else self._refuse(400, "not a touch")
                name = path.removeprefix("/api/")
                if not path.startswith("/api/") or name not in READ | ACT:
                    return self._json(404, {"error": "only on the PC"})
                try:
                    return self._json(200, srv.call(name, args))
                except TypeError:
                    return self._json(400, {"error": "wrong call"})
        return H


def status(server: PhoneServer | None, key: str, error: str = "") -> dict:
    """What the PC's window shows: the addresses, each with its QR code (the key is inside it)."""
    if server is None:
        return {"on": False, "error": error}
    shown = [{"kind": k, "url": f"http://{ip}:{server.port}", "qr": phone_qr.svg(f"http://{ip}:{server.port}/#k={key}")}
             for k, ip in addresses().items()]
    return {"on": True, "error": "", "key": f"{key[:4]}-{key[4:]}", "addresses": shown, "phones": server.phones()}
