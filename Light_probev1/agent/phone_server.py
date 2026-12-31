"""Light AI on the phone: the same page, served to Tailscale (and to the home Wi-Fi when the player allows it), with a key.

Off until the player switches it on (Setup & settings > Phone). Who can use it:
- only the player's own Tailscale devices. The devices of the local network too, once "Allow my home Wi-Fi" is on.
  An address of the Internet is always refused, even through an open router port;
- only with the key (typed, or inside the QR code). A new key disconnects every phone;
- only the calls of READ and ACT below: watch, start and stop, choose the model, and how a session is played. Nothing that
  downloads, deletes, opens something on the PC, changes the connection to MuMu or updates Light AI is among them.
The local network is plain HTTP (no certificate for a home address); Tailscale encrypts by itself.
"""
from __future__ import annotations

import ctypes
import hmac
import inspect
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import socket
import socketserver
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
# The least a phone needs. A new call of the page stays with the PC until it is written here, and in CALLS of phone.js
READ = {"init", "poll", "settings", "models", "history", "ui_error"}
ACT = {"set_world", "set_cfg", "select_model", "toggle_ai", "stop_after_match"}
# The settings a phone may change: how a session is played and when it stops. Every other one stays with the PC, also the
# ones added later: gems to spend, sharing battles, how Light AI reaches MuMu, what opens a window or writes on the PC.
PHONE_MAY_SET = ({"lang", "bridge", "deck", "mode", "auto", "start_first", "matches", "stop3", "human", "human_drag", "emotes",
                  "ladder", "drop_from", "floor_on"}
                 | {f"{ladder}_{rule}" for ladder in ("tr", "md", "st") for rule in ("down", "up", "cur", "floor", "target")})
PHONE_CFG = {"compact": False, "telemetry_prompted": True}      # what the phone's page is told: never the small window, never the question about sharing
MAX_OPEN, MAX_OPEN_EACH = 48, 16                       # connections at a time, in all and for one device (a browser uses six)
COOKIE_S = 30 * 24 * 3600                              # a phone enters again after this long
PHONE_ERRORS = 20                                      # display errors of the phones written in the PC's log, in all
TYPES = {".js": "text/javascript", ".css": "text/css", ".jpg": "image/jpeg", ".png": "image/png", ".svg": "image/svg+xml"}
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
HOME = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8")]
BODY_MAX = 64 * 1024
TRIES, TRIES_ALL, WAIT_S = 5, 60, 60.0                 # wrong keys: per device, for all of them together, then a pause


def new_key() -> str:
    return "".join(secrets.choice(KEY_CHARS) for _ in range(8))


def clean_key(text) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())[:32]


def allowed_address(ip: str, wifi: bool = True) -> bool:
    """wifi: the devices of the local network may enter too. This PC itself always may (it needs the key like the others)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and (a in TAILSCALE or a.is_loopback or (wifi and any(a in n for n in HOME)))


def allowed_host(host: str) -> bool:
    """The name typed in the browser: an address of ours, or this PC's name. Another site's name pointed at us is refused."""
    name = host.rsplit(":", 1)[0].lower() if ":" in host else host.lower()
    return allowed_address(name) or name.endswith((".ts.net", ".local")) or bool(re.fullmatch(r"[a-z0-9-]+", name))


def _mac_addresses() -> list[str]:
    """On a Mac the computer's own name often leads nowhere, or takes long to look up: ask the system for its addresses."""
    try:
        text = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return re.findall(r"(?m)^\s+inet (\d+\.\d+\.\d+\.\d+)", text)


def own_addresses() -> list[str]:
    """Every IPv4 address of this computer, the one of its main network first."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))                # sends nothing: only asks Windows which network it would use
            found.append(s.getsockname()[0])
    except OSError:
        pass
    if sys.platform == "darwin":
        found += _mac_addresses()
    else:
        try:
            found += socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            pass
    return found


def addresses() -> dict[str, str]:
    """{"home": the address on the local network, "tailscale": ...}; a missing one is not connected."""
    out = {}
    for ip in own_addresses():
        a = ipaddress.ip_address(ip)
        if a in TAILSCALE:
            out.setdefault("tailscale", ip)
        elif allowed_address(ip) and not a.is_loopback and not a.is_link_local:
            out.setdefault("home", ip)
    return out


class Screen:
    """The pictures of MuMu: starts phone_screen.py when someone watches, stops it when nobody does."""
    IDLE_S = 20.0
    AGAIN_S = 5.0                                      # between two starts of the program

    def __init__(self, command) -> None:
        self._command = command                        # () -> (args, options of Popen)
        self._cond = threading.Condition()
        self._proc: subprocess.Popen | None = None
        self._pic, self._seq, self._error, self._asked = b"", 0, "", 0.0
        self._watched = ("", 0.0)                      # the last quality asked of the program, and when
        self._closed = False
        self._started = 0.0

    def _start_locked(self) -> None:
        if self._closed or (self._proc is not None and self._proc.poll() is None):
            return
        if time.monotonic() - self._started < self.AGAIN_S:      # MuMu is closed: the page asks every second, and each start costs the PC
            return
        self._started = time.monotonic()
        args, options = self._command()
        self._pic, self._error, self._watched = b"", "", ("", 0.0)
        try:
            self._proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options)
        except (OSError, ValueError) as err:           # the program is missing: say it, do not drop the phone
            self._proc, self._error = None, f"The screen program could not start: {err}"[:200]
            return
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
            with self._cond:                           # seen idle and forgotten in one go: a phone that comes back right
                idle = time.monotonic() - self._asked > self.IDLE_S      # now starts a new one at once
                if idle and self._proc is proc:
                    self._proc, self._started = None, 0.0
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

    def _watch_locked(self, quality: str, ai: bool) -> None:
        now = time.monotonic()
        if now - self._watched[1] > 0.5:               # not once per picture, and two phones that want two qualities take turns
            self._watched = (quality, now)
            self._order({"c": "watch", "q": quality, "ai": ai})

    def next(self, after: int, quality: str, wait: float = 4.0, ai: bool = False) -> tuple[int, bytes, str]:
        """The newest picture once it is not number `after`: (number, JPEG, "") or (after, b"", why).
        ai: the AI is playing, so the program takes fewer pictures and leaves the PC to it."""
        with self._cond:
            self._asked = time.monotonic()
            self._start_locked()
            self._watch_locked(quality, ai)
            self._cond.wait_for(lambda: self._closed or self._error or (self._pic and self._seq > after), wait / 2)
            if not (self._closed or self._error or (self._pic and self._seq > after)):
                self._watch_locked(quality, ai)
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
    # Windows would let another program take the same port. Elsewhere this only means "the port we just closed can be
    # opened again at once": without it a Mac moves to the next port for half a minute, and the phone's saved page is lost
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # not the HTTP server's own: it looks up this computer's name, which takes up to 30 s on some Macs
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def __init__(self, *args, wifi: bool = False, **kwargs) -> None:
        self.wifi = wifi
        self._open: dict[int, tuple[str, object]] = {}      # the connections of the phones: address, socket
        self._open_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def verify_request(self, request, client_address) -> bool:
        if not allowed_address(client_address[0], self.wifi):
            return False
        if ipaddress.ip_address(client_address[0]) in TAILSCALE:
            # some Internet providers hand out these addresses too: Tailscale only arrives on our own Tailscale address
            try:
                if ipaddress.ip_address(request.getsockname()[0]) not in TAILSCALE:
                    return False
            except (OSError, ValueError):
                return False
        with self._open_lock:
            # silent devices must not use up the PC, and one device must not take every place from the phones
            if len(self._open) >= MAX_OPEN or [ip for ip, _ in self._open.values()].count(client_address[0]) >= MAX_OPEN_EACH:
                return False
            self._open[id(request)] = (client_address[0], request)
        return True

    def shutdown_request(self, request) -> None:
        with self._open_lock:
            self._open.pop(id(request), None)
        super().shutdown_request(request)

    def cut(self) -> None:
        """End every connection. A browser keeps its own open for the next question: left alone, a phone would go on talking to
        this page after it was closed, be told that its key is wrong and lose its cookie, while the new page waits for it."""
        with self._open_lock:
            for _, request in self._open.values():
                try:
                    request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass                               # already gone

    def handle_error(self, request, client_address) -> None:
        pass                                           # a phone that leaves the network in the middle of an answer


class PhoneServer:
    def __init__(self, api, ui: Path, key: str, secret: str, screen_command, log=lambda text, tag: None,
                 port: int = PORT, host: str = "0.0.0.0", wifi: bool = False) -> None:
        self.wifi, self.waiting = wifi, host != "0.0.0.0"      # waiting: open to this PC only, until the firewall has its rule
        self.api, self.ui, self.guard, self.log = api, Path(ui).resolve(), Guard(key, secret), log
        self.screen = Screen(screen_command)
        self._seen: dict[str, float] = {}
        self._errors: set[str] = set()
        # the files of the page, listed once. What a device asks for is only looked up here and never given to Windows as a
        # path: a network name in it would make Windows sign in to that device with this account, before any key is checked
        self._static = {"/" + p.relative_to(self.ui).as_posix(): p for p in self.ui.rglob("*")
                        if p.is_file() and p.suffix.lower() != ".html"}
        self.http = None
        for p in range(port, port + 10) if port else (0,):
            try:
                self.http = _Server((host, p), self._handler(), wifi=wifi)
                break
            except OSError as err:
                last = err
        if self.http is None:
            raise OSError(f"no free port from {port} to {port + 9}: {last}")
        self.port = self.http.server_address[1]
        threading.Thread(target=self._run, name="phone-server", daemon=True).start()

    def _run(self) -> None:
        awake = None
        if sys.platform == "win32":                    # the PC stays awake while the phone page is on; ends with this thread
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        elif sys.platform == "darwin":                 # the same on a Mac: macOS's own tool, which ends with Light AI or with this page
            try:
                awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
        try:
            self.http.serve_forever(poll_interval=0.3)
        finally:
            if awake is not None:
                awake.terminate()

    def close(self) -> None:
        self.guard.secret = ""                         # connections still open are refused from now on
        self.http.shutdown()
        self.http.server_close()
        self.http.cut()
        self.screen.close()

    def ai_plays(self) -> bool:
        """A session of the AI is on: fewer pictures are taken, so that the PC is the AI's."""
        running = getattr(self.api, "_running", None)
        try:
            return bool(running()) if callable(running) else False
        except Exception:
            return False

    def ai_in_battle(self) -> bool:
        """The AI is starting or in a battle: its finger is on the game. Between two battles the phone may touch again
        (a window to close, or OK and Battle when Auto-play is off)."""
        api = self.api
        return self.ai_plays() and bool(getattr(api, "_starting", False) or getattr(api, "_in_match", False)
                                        or getattr(api, "_live", None) is not None)

    def phones(self) -> int:
        now = time.monotonic()
        self._seen = {ip: t for ip, t in list(self._seen.items()) if now - t < 10}
        return len(self._seen)

    def reached(self) -> bool:
        """A device that is not this PC is using the page right now: the firewall lets it in, whatever its rules look like.
        With the home Wi-Fi allowed, only a device of the Wi-Fi proves it: Tailscale can be let in alone."""
        self.phones()
        mine = set(own_addresses())                    # also the ones not shown: this PC's own browser proves nothing
        return any(ip not in mine and not ipaddress.ip_address(ip).is_loopback and not (self.wifi and ipaddress.ip_address(ip) in TAILSCALE)
                   for ip in list(self._seen))

    # ------------------------------------------------------------------ the calls of the page
    def call(self, name: str, args: list) -> object:
        if name == "set_cfg" and (len(args) != 2 or not isinstance(args[0], str) or args[0] not in PHONE_MAY_SET):
            return {"ok": False}
        fn = getattr(self.api, name)
        try:
            inspect.signature(fn).bind(*args)          # a wrong call is answered here, not written in the PC's log each time
        except ValueError:
            pass                                       # no signature to read: let it try
        if name == "ui_error":                         # the phones get their own small share of the log, the PC keeps its own
            text = str(args[0])[:300] if args else ""
            if text in self._errors or len(self._errors) >= PHONE_ERRORS:
                return {"ok": True}
            self._errors.add(text)
        out = fn(*args)
        if name in ("init", "poll") and isinstance(out, dict):
            out = {**out, "update": {"state": "none"}}      # Light AI is updated from the PC
        if name in ("init", "settings") and isinstance(out, dict) and isinstance(out.get("cfg"), dict):
            # a copy: the settings of the PC stay as they are
            out = {**out, "cfg": {**out["cfg"], **PHONE_CFG}, "phone_may_set": sorted(PHONE_MAY_SET)}
        return out

    def page(self) -> bytes:
        html = (self.ui / "index.html").read_text("utf-8")
        head = ('<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
                '<meta name="theme-color" content="#0a0c10"><meta name="mobile-web-app-capable" content="yes">'
                '<meta name="apple-mobile-web-app-capable" content="yes">'
                '<link rel="icon" href="assets/light_logo.jpg"><link rel="apple-touch-icon" href="assets/light_logo.jpg">'
                '<link rel="stylesheet" href="phone.css">')
        html = html.replace("</head>", head + "</head>", 1)
        html = html.replace('<html lang="en"', '<html class="phone" lang="en"', 1)      # from the first moment: never the look of the PC's window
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
                size = self.headers.get("Content-Length", "")
                if self.command == "POST" and not self._body_read and size.isascii() and size.isdigit() and int(size) <= BODY_MAX:
                    try:                               # a short one is read first: closing on unread data makes Windows cut the
                        self.rfile.read(int(size))     # connection, and the device would see a lost network, not our answer
                    except OSError:
                        pass
                self._json(code, {"error": why})

            _body_read = True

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
                    lang = lang if re.fullmatch(r"[a-z]{2}", lang) else "en"
                    return self._send(200, html.replace('data-lang="en"', f'data-lang="{lang}"').encode("utf-8"),
                                      "text/html; charset=utf-8")
                if url.path == "/screen":
                    if not self._inside():
                        return self._refuse(401, "key")
                    q = parse_qs(url.query)
                    after = q.get("after", ["0"])[0]
                    after = int(after) if after.isascii() and after.isdigit() and len(after) < 16 else 0
                    n, pic, why = srv.screen.next(after, q.get("q", ["normal"])[0][:10], ai=srv.ai_plays())
                    if pic:
                        return self._send(200, pic, "image/jpeg", X_Number=str(n))
                    return self._json(503, {"error": why}) if why else self._send(204)
                f = srv._static.get(url.path)
                if f is None:
                    return self._send(404, b"{}")
                # our own table first: Windows keeps these types in its registry, where ".js" is sometimes plain text,
                # and a browser told "nosniff" then refuses every script
                kind = TYPES.get(f.suffix.lower()) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                return self._send(200, f.read_bytes(), kind)

            do_HEAD = do_GET

            def do_POST(self):
                self._body_read = False
                host, ip = self.headers.get("Host", ""), self.client_address[0]
                if not allowed_host(host) or self.headers.get("Origin") != "http://" + host:
                    return self._refuse(403, "unknown address")        # another site must not act through this phone
                size = self.headers.get("Content-Length", "")
                if not (size.isascii() and size.isdigit()) or int(size) > BODY_MAX:
                    return self._refuse(413, "too long")
                raw, path = self.rfile.read(int(size)), urlsplit(self.path).path
                self._body_read = True
                try:
                    args = json.loads(raw or b"[]")
                except (ValueError, RecursionError):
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
                                                                    f"SameSite=Lax; Max-Age={COOKIE_S}")
                if not self._inside():
                    return self._refuse(401, "key")
                if not isinstance(args, list) or len(args) > 200:
                    return self._refuse(400, "not a list")
                if path == "/touch":
                    if not srv.api._cfg.get("phone_touch"):
                        return self._json(403, {"error": "touch off"})
                    if srv.ai_in_battle():
                        # the emulator has one finger and the AI is using it: a touch from here would move or drop its card,
                        # and Light AI would then slow its own touches down for the rest of the session
                        srv.screen.touch([["cancel", 0, 0, 0]])    # ours, if it was down when PLAY was pressed: lifted, never played late
                        return self._json(409, {"error": "the AI is playing"})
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
                except Exception as err:               # an answer in every case: a dropped connection looks like a lost network
                    srv.log(f"Phone page: {name} failed ({type(err).__name__}: {str(err)[:120]}).", "warn")
                    return self._json(500, {"error": "failed on the PC, see its log"})
        return H


def status(server: PhoneServer | None, key: str, error: str = "") -> dict:
    """What the PC's window shows: the addresses, each with its QR code (the key is inside it)."""
    if server is None:
        return {"on": False, "error": error}
    shown = [{"kind": k, "url": f"http://{ip}:{server.port}", "qr": phone_qr.svg(f"http://{ip}:{server.port}/#k={key}")}
             for k, ip in addresses().items() if k != "home" or server.wifi]
    return {"on": True, "error": "", "wifi": server.wifi, "waiting": server.waiting, "key": f"{key[:4]}-{key[4:]}", "addresses": shown, "phones": server.phones()}
