"""Phone page: who may enter, what a phone may do, and a finger that is never left down on the game."""
import http.client
import json
import re
import sys
import unittest

import tempfile
from pathlib import Path
from unittest import mock

import light_app as A
import phone_firewall as F
import phone_qr as Q
import phone_screen as S
import phone_server as P

FAKE_SCREEN = """
import struct, sys
for line in sys.stdin:
    if '"watch"' in line:
        sys.stdout.buffer.write(b"J" + struct.pack(">I", 4) + b"\\xff\\xd8ok"); sys.stdout.flush()
"""


class FakeApi:
    def __init__(self):
        self._cfg, self.done = {"lang": "es", "phone_touch": True, "compact": True, "telemetry_prompted": False}, []

    def init(self):
        return {"cfg": self._cfg, "update": {"state": "available"}}

    def settings(self):
        return {"cfg": self._cfg, "models": []}

    def poll(self, since=0):
        return {"logs": [], "update": {"state": "available"}}

    def set_cfg(self, key, value):
        self.done.append((key, value))
        return {"ok": True, "value": value}

    def toggle_ai(self):
        self.done.append("toggle")
        return {"ok": True}

    def open_folder(self, which):
        self.done.append("folder")


class PhoneCase(unittest.TestCase):
    """A phone server on this PC only, with a made-up Light AI behind it."""
    KEY, SECRET = "ABCD2345", "s" * 43

    def setUp(self):
        # the tests ask faster than a phone: the place of a closed connection is given back a moment later
        each = mock.patch.object(P, "MAX_OPEN_EACH", 10 ** 6)
        each.start()
        self.addCleanup(each.stop)
        self.api = FakeApi()
        self.srv = P.PhoneServer(self.api, A.UI_DIR, self.KEY, self.SECRET,
                                 lambda: ([sys.executable, "-c", FAKE_SCREEN], {}), port=0, host="127.0.0.1")
        self.addCleanup(self.srv.close)
        self.host = f"127.0.0.1:{self.srv.port}"

    def ask(self, method, path, data=None, inside=True, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        self.addCleanup(c.close)
        h = {"Host": self.host, "Origin": "http://" + self.host}
        if inside:
            h["Cookie"] = f"{P.COOKIE}={self.SECRET}"
        c.request(method, path, None if data is None else json.dumps(data), {**h, **headers})
        r = c.getresponse()
        body = r.read()
        c.close()                                           # one device may only keep a few connections open
        return r.status, body, r


class ServerTest(PhoneCase):
    def test_nothing_without_the_key(self):
        self.assertIn(b'id="k"', self.ask("GET", "/", inside=False)[1])
        for path in ("/api/poll", "/api/toggle_ai", "/touch"):
            self.assertEqual(self.ask("POST", path, [], inside=False)[0], 401)
        self.assertEqual(self.ask("GET", "/screen", inside=False)[0], 401)
        self.assertEqual(self.api.done, [])

    def test_enter_with_the_key(self):
        code, _, r = self.ask("POST", "/enter", {"key": "abcd-2345"}, inside=False)
        self.assertEqual(code, 200)
        self.assertIn("HttpOnly", r.getheader("Set-Cookie"))
        self.assertIn(b"phone.js", self.ask("GET", "/")[1])

    def test_wrong_keys_make_it_wait(self):
        for _ in range(P.TRIES):
            self.assertEqual(self.ask("POST", "/enter", {"key": "WRONG"}, inside=False)[0], 403)
        self.assertEqual(self.ask("POST", "/enter", {"key": self.KEY}, inside=False)[0], 429)

    def test_another_site_cannot_act(self):
        self.assertEqual(self.ask("POST", "/api/toggle_ai", [], Origin="http://evil.example.com")[0], 403)
        self.assertEqual(self.ask("GET", "/", Host="evil.example.com")[0], 403)
        self.assertEqual(self.api.done, [])

    def test_what_belongs_to_the_pc_stays_there(self):
        for name in ("open_folder", "install_update", "import_model", "phone_status", "phone_new_key", "phone_firewall", "set_compact", "_save_prefs", "__init__"):
            self.assertEqual(self.ask("POST", "/api/" + name, ["models"])[0], 404, name)
        self.assertLessEqual(P.PHONE_MAY_SET, set(A.DEFAULT_CFG))
        for key in set(A.DEFAULT_CFG) - P.PHONE_MAY_SET:      # everything not named for the phone, also what is added later
            self.assertEqual(json.loads(self.ask("POST", "/api/set_cfg", [key, False])[1]), {"ok": False}, key)
        for key in ("gem_limit", "telemetry", "telemetry_prompted", "online_count", "rootless", "attest", "prep", "overlay",
                    "overlay_trails", "emote_btn", "adb", "port", "phone_on", "phone_touch", "auto_update", "compact", "top"):
            self.assertNotIn(key, P.PHONE_MAY_SET)
        for args in ([], ["matches"], [["matches"], 3], [{"matches": 1}, 3], ["matches", 3, 4], [None, 3]):
            self.assertEqual(json.loads(self.ask("POST", "/api/set_cfg", args)[1]), {"ok": False}, args)
        self.assertEqual(self.ask("POST", "/api/test_emote", ["450,1000"])[0], 404)      # it taps where the caller says
        self.assertEqual(self.api.done, [])
        self.assertEqual(json.loads(self.ask("POST", "/api/poll", [0])[1])["update"], {"state": "none"})

    def test_what_a_phone_can_do(self):
        self.ask("POST", "/api/toggle_ai", [])
        self.ask("POST", "/api/set_cfg", ["matches", 3])
        self.assertEqual(self.api.done, ["toggle", ("matches", 3)])
        for name in P.READ | P.ACT:
            self.assertTrue(callable(getattr(A.Api, name, None)), name)

    def test_files_outside_the_page_are_not_served(self):
        for path in ("/../light_app.py", "/%2e%2e/launcher_prefs.json", "/phone.html", "/C:/Windows/win.ini"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)

    def test_picture_and_touch(self):
        code, pic, r = self.ask("GET", "/screen?after=0")
        self.assertEqual((code, pic, r.getheader("X-Number")), (200, b"\xff\xd8ok", "1"))
        self.assertEqual(json.loads(self.ask("POST", "/touch", [["down", 0.5, 0.5, 0], ["up", 0.5, 0.5, 9]])[1]), {"ok": True})
        self.assertEqual(self.ask("POST", "/touch", [["down", "a", 0, 0]])[0], 400)
        self.api._cfg["phone_touch"] = False
        self.assertEqual(self.ask("POST", "/touch", [["down", 0.5, 0.5, 0]])[0], 403)

    def test_closed_means_closed(self):
        self.ask("GET", "/screen?after=0")
        proc = self.srv.screen._proc
        self.srv.close()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(self.srv.guard.knows(f"{P.COOKIE}={self.SECRET}"))
        self.assertFalse(self.srv.guard.knows(f"{P.COOKIE}="))


class AccessTest(PhoneCase):
    """What the review of who may do what found."""

    def test_what_a_device_asks_for_never_reaches_windows_as_a_path(self):
        # a network name in the path would make Windows sign in to that device with this account, key or no key
        def never(*a, **k):
            raise AssertionError("the request text was given to the file system")
        with mock.patch.object(P.Path, "resolve", never), mock.patch.object(P.Path, "is_file", never), \
                mock.patch.object(P.Path, "read_text", never):
            for path in ("/\\\\127.0.0.1\\share\\x", "/\\/127.0.0.1/share/x", "//127.0.0.1/share/x.js", "/..\\light_app.py", "/C:\\Windows\\win.ini",
                         "/I18N.JS", "/i18n.js.", "/i18n.js::$DATA", "/lang\\es.js"):
                for inside in (False, True):
                    self.assertEqual(self.ask("GET", path, inside=inside)[0], 404, path)
        self.assertEqual(self.ask("GET", "/i18n.js", inside=False)[0], 200)
        self.assertEqual(self.ask("GET", "/lang/es.js", inside=False)[0], 200)
        self.assertEqual(self.ask("GET", "/lang/zh.js", inside=False)[0], 200)
        self.assertFalse([p for p in self.srv._static if p.endswith(".html")])

    def test_the_phone_is_told_what_it_may_set(self):
        out = json.loads(self.ask("POST", "/api/init", [])[1])
        self.assertEqual(out["phone_may_set"], sorted(P.PHONE_MAY_SET))
        self.assertIn("pcOnly(new Set(j.phone_may_set))", (A.UI_DIR / "phone.js").read_text("utf-8"))

    def test_only_the_least_a_phone_needs(self):
        js = (A.UI_DIR / "phone.js").read_text("utf-8")
        calls = set(re.findall(r'"(\w+)"', re.search(r"const CALLS = new Set\(\[(.*?)\]\)", js)[1]))
        self.assertEqual(calls, P.READ | P.ACT)
        self.assertEqual(P.ACT, {"set_world", "set_cfg", "select_model", "toggle_ai", "stop_after_match"})
        for name in ("download_model", "cancel_download", "uninstall_model", "prepare_probe", "test_adb", "check_setup", "test_rating_read",
                     "copy_deck", "load_rapi_decks", "model_catalog", "download_status", "copied_decks", "rapi_decks", "parse_deck"):
            self.assertEqual(self.ask("POST", "/api/" + name, [])[0], 404, name)
        self.assertEqual(self.api.done, [])
        self.assertNotIn('data-p="decks"', (A.UI_DIR / "phone.html").read_text("utf-8"))
        self.assertEqual((A.DEFAULT_CFG["phone_on"], A.DEFAULT_CFG["phone_touch"], A.DEFAULT_CFG["phone_wifi"]), (False, False, False))
        self.assertNotIn("phone_wifi", P.PHONE_MAY_SET)

    def test_the_home_wifi_only_when_the_player_allows_it(self):
        class Sock:
            def __init__(self, mine):
                self.mine = mine

            def getsockname(self):
                return (self.mine, 8790)
        http_ = self.srv.http
        self.assertFalse(http_.wifi)
        for wifi in (False, True):
            http_.wifi = wifi
            for mine, peer, ok in (("192.168.1.10", "192.168.1.7", wifi), ("10.0.0.2", "10.0.0.3", wifi), ("169.254.1.1", "169.254.1.2", wifi),
                                   ("100.90.1.1", "100.101.102.103", True), ("127.0.0.1", "127.0.0.1", True), ("192.168.1.10", "8.8.8.8", False)):
                s = Sock(mine)
                self.assertIs(http_.verify_request(s, (peer, 5555)), ok, (wifi, mine, peer))
                with http_._open_lock:
                    http_._open.pop(id(s), None)
        with mock.patch.object(P, "addresses", lambda: {"home": "192.168.1.10", "tailscale": "100.90.1.1"}):
            self.assertEqual([a["kind"] for a in P.status(self.srv, self.KEY)["addresses"]], ["tailscale"])
            self.srv.wifi = True
            self.assertEqual([a["kind"] for a in P.status(self.srv, self.KEY)["addresses"]], ["home", "tailscale"])

    def test_a_phone_enters_again_after_a_month(self):
        cookie = self.ask("POST", "/enter", {"key": self.KEY}, inside=False)[2].getheader("Set-Cookie")
        self.assertIn("Max-Age=2592000", cookie)

    def test_an_answer_in_every_case(self):
        def poll(since=0):
            raise RuntimeError("boom")
        self.api.poll = poll
        code, body, _ = self.ask("POST", "/api/poll", [0])
        self.assertEqual((code, "error" in json.loads(body)), (500, True))
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        self.addCleanup(c.close)
        c.request("POST", "/enter", "[" * 60000, {"Host": self.host, "Origin": "http://" + self.host, "Content-Type": "application/json"})
        self.assertEqual(c.getresponse().status, 400)                      # brackets inside brackets, 60000 deep
        for after in ("9" * 5000, "%C2%B2", "-1", "1e3"):
            self.assertEqual(self.ask("GET", "/screen?after=" + after)[0], 200, after[:8])

    def test_silent_devices_cannot_use_up_the_pc(self):
        import socket
        with mock.patch.object(P, "MAX_OPEN", 3):
            idle = [socket.create_connection(("127.0.0.1", self.srv.port), timeout=5) for _ in range(3)]
            try:
                deadline = P.time.monotonic() + 5
                while len(self.srv.http._open) < 3 and P.time.monotonic() < deadline:
                    P.time.sleep(0.02)
                with self.assertRaises((OSError, http.client.HTTPException)):
                    self.ask("POST", "/api/poll", [0])
            finally:
                [s.close() for s in idle]
            deadline = P.time.monotonic() + 5
            while self.srv.http._open and P.time.monotonic() < deadline:
                P.time.sleep(0.02)
            self.assertEqual(self.ask("POST", "/api/poll", [0])[0], 200)

    def test_starting_never_looks_up_the_name_of_the_computer(self):
        with mock.patch.object(P.socket, "getfqdn", side_effect=AssertionError("slow on some Macs")):
            srv = P.PhoneServer(self.api, A.UI_DIR, self.KEY, self.SECRET, lambda: ([sys.executable, "-c", "pass"], {}), port=0, host="127.0.0.1")
            self.addCleanup(srv.close)
        self.assertEqual(srv.http.server_port, srv.port)
        self.assertIn(b'<html class="phone" lang="en"', srv.page())
        text = "lo0: flags\n\tinet 127.0.0.1 netmask 0xff000000\nen0: flags\n\tinet6 fe80::1\n\tinet 192.168.1.20 netmask 0xffffff00\nutun4:\n\tinet 100.101.102.103 --> 100.101.102.103\n"
        with mock.patch.object(P.sys, "platform", "darwin"), mock.patch.object(P.socket, "socket", side_effect=OSError), \
                mock.patch.object(P.subprocess, "run", return_value=mock.Mock(stdout=text)):
            self.assertEqual(P.addresses(), {"home": "192.168.1.20", "tailscale": "100.101.102.103"})

    def test_tailscale_addresses_only_through_tailscale(self):
        class Sock:
            def __init__(self, mine):
                self.mine = mine

            def getsockname(self):
                return (self.mine, 8790)
        http_ = self.srv.http
        http_.wifi = True
        for mine, peer, ok in (("192.168.1.10", "192.168.1.7", True), ("100.90.1.1", "100.101.102.103", True),
                               ("192.168.1.10", "100.101.102.103", False),      # an Internet provider's shared network, through a router port
                               ("192.168.1.10", "8.8.8.8", False)):
            s = Sock(mine)
            self.assertIs(http_.verify_request(s, (peer, 5555)), ok, (mine, peer))
            with http_._open_lock:
                http_._open.pop(id(s), None)

    def test_play_twice_at_the_same_moment_is_one_session(self):
        import threading
        api = A.Api.__new__(A.Api)
        inside, most, lock = [0], [0], threading.Lock()

        def start(self_):
            with lock:
                inside[0] += 1
                most[0] = max(most[0], inside[0])
            P.time.sleep(0.05)
            with lock:
                inside[0] -= 1
            return {"ok": True}
        with mock.patch.object(A.Api, "_start_ai", start):
            threads = [threading.Thread(target=api.start_ai) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(most[0], 1)


class ScreenTest(PhoneCase):
    """What the review of the pictures and of the touches found."""

    def test_no_touch_from_the_phone_while_the_ai_plays(self):
        self.ask("GET", "/screen?after=0")
        sent = []
        self.srv.screen.touch = lambda events: sent.append(events) or True
        self.api._running = lambda: True
        for battle in ({"_starting": True}, {"_in_match": True}, {"_live": {"crowns": [0, 0]}}):
            sent.clear()
            for k in ("_starting", "_in_match", "_live"):
                setattr(self.api, k, battle.get(k, False if k != "_live" else None))
            self.assertEqual(self.ask("POST", "/touch", [["down", 0.5, 0.5, 0]])[0], 409, battle)
            self.assertEqual(sent, [[["cancel", 0, 0, 0]]])    # a finger that was down when PLAY was pressed is lifted
        self.api._starting, self.api._in_match, self.api._live = False, False, None
        sent.clear()                                       # between two battles: a window to close, OK and Battle by hand
        self.assertEqual(self.ask("POST", "/touch", [["down", 0.5, 0.5, 0]])[0], 200)
        self.assertEqual(sent, [[["down", 0.5, 0.5, 0]]])
        self.api._running, self.api._in_match = (lambda: False), True      # a stale mark after the session ended
        self.assertEqual(self.ask("POST", "/touch", [["down", 0.5, 0.5, 0]])[0], 200)
        js = (A.UI_DIR / "phone.js").read_text("utf-8")
        self.assertIn("r.status === 409", js)

    def test_fewer_pictures_are_asked_while_the_ai_plays(self):
        orders = []
        self.srv.screen._order = lambda order: orders.append(order) or True
        self.api._running = lambda: True
        self.ask("GET", "/screen?after=0")
        self.assertTrue(orders and all(o["ai"] is True for o in orders if o["c"] == "watch"))
        self.assertEqual((S.rate("normal", True), S.rate("normal", False)), (S.AI_FPS, S.FPS))
        self.assertEqual((S.rate("fast", True), S.rate("sharp", True)), (30, 30))
        self.assertLess(S.AI_FPS, S.FPS)

    def test_touches_that_were_waiting_are_not_played_into_the_battle_of_the_ai(self):
        import queue
        waiting = queue.Queue()
        S.take_orders([["down", 0.1, 0.1, 0], ["up", 0.1, 0.1, 30]] * 30, waiting)
        self.assertEqual(waiting.qsize(), 60)
        S.take_orders([["cancel", 0, 0, 0]], waiting)
        self.assertEqual([waiting.get_nowait()[0]], ["cancel"])
        self.assertTrue(waiting.empty())
        S.take_orders([["down", 0, 0, 0]] + [["move", 0.5, 0.5, 8]] * (S.MOVES_WAITING + 50) + [["up", 1, 1, 8]], waiting)
        kinds = [waiting.get_nowait()[0] for _ in range(waiting.qsize())]
        self.assertEqual((kinds[0], kinds[-1], kinds.count("move")), ("down", "up", S.MOVES_WAITING))

    def test_one_device_cannot_take_every_place(self):
        import socket
        with mock.patch.object(P, "MAX_OPEN_EACH", 3):
            idle = [socket.create_connection(("127.0.0.1", self.srv.port), timeout=5) for _ in range(3)]
            try:
                deadline = P.time.monotonic() + 5
                while len(self.srv.http._open) < 3 and P.time.monotonic() < deadline:
                    P.time.sleep(0.02)
                with self.assertRaises((OSError, http.client.HTTPException)):
                    self.ask("POST", "/api/poll", [0])
                class Sock:
                    def getsockname(self):
                        return ("192.168.1.10", 8790)
                other = Sock()
                self.srv.http.wifi = True
                self.assertTrue(self.srv.http.verify_request(other, ("192.168.1.77", 5555)))      # another device still gets in
                with self.srv.http._open_lock:
                    self.srv.http._open.pop(id(other), None)
            finally:
                [s.close() for s in idle]

    def test_wrong_calls_and_display_errors_do_not_fill_the_log_of_the_pc(self):
        logged = []
        self.srv.log = lambda text, tag: logged.append(text)
        self.api.ui_error = lambda text: self.api.done.append(text) or {"ok": True}
        for args in ([1], [1, 2, 3], [None, None, None, None]):
            self.assertEqual(self.ask("POST", "/api/toggle_ai", args)[0], 400)
            self.assertEqual(self.ask("POST", "/api/poll", [1, *args])[0], 400)
        self.assertEqual((self.api.done, logged), ([], []))     # refused here: nothing reached Light AI, nothing was written
        for i in range(P.PHONE_ERRORS + 30):
            self.ask("POST", "/api/ui_error", [f"error {i}"])
        self.ask("POST", "/api/ui_error", ["error 1"])
        self.assertEqual(len([d for d in self.api.done if str(d).startswith("error")]), P.PHONE_ERRORS)

        def poll(since=0):
            raise RuntimeError("boom")
        self.api.poll = poll
        self.assertEqual(self.ask("POST", "/api/poll", [0])[0], 500)
        self.assertTrue(any("poll failed" in t and "boom" in t for t in logged))

    def test_two_phones_with_two_qualities_do_not_flood_the_program(self):
        orders = []
        screen = P.Screen(lambda: ([sys.executable, "-c", "import sys; sys.stdin.read()"], {}))
        self.addCleanup(screen.close)
        screen._order = lambda order: orders.append(order) or True
        with screen._cond:
            screen._start_locked()
            for i in range(200):
                screen._watch_locked("fast" if i % 2 else "sharp", False)
        self.assertEqual(len(orders), 1)

    def test_a_closed_mumu_does_not_start_the_program_again_and_again(self):
        starts = []

        def command():
            starts.append(1)
            return [sys.executable, "-c", "pass"], {}      # ends at once, like the real one when MuMu is closed
        screen = P.Screen(command)
        self.addCleanup(screen.close)
        self.assertEqual(screen.next(0, "normal", wait=0.4)[1], b"")
        screen._proc.wait(10)                              # it is gone: the page asks again every second or so
        for _ in range(4):
            self.assertEqual(screen.next(0, "normal", wait=0.2)[1], b"")
        self.assertEqual(len(starts), 1)
        self.assertIn("MuMu", screen.next(0, "normal", wait=0.2)[2])
        screen._started -= P.Screen.AGAIN_S                # later
        screen.next(0, "normal", wait=0.2)
        self.assertEqual(len(starts), 2)

    def test_a_phone_that_comes_back_while_the_program_is_being_ended_gets_a_new_one(self):
        screen = P.Screen(lambda: ([sys.executable, "-c", FAKE_SCREEN], {}))
        self.addCleanup(screen.close)
        with mock.patch.object(P.Screen, "IDLE_S", 0.1):
            self.assertEqual(screen.next(0, "normal")[1], b"\xff\xd8ok")
            first = screen._proc
            deadline = P.time.monotonic() + 6
            while screen._proc is first and P.time.monotonic() < deadline:
                P.time.sleep(0.05)
            self.assertIsNone(screen._proc)                # forgotten before it is ended, not after
        n, pic, why = screen.next(0, "normal")
        self.assertEqual((pic, why), (b"\xff\xd8ok", ""))
        self.assertIsNot(screen._proc, first)

    def test_only_a_plain_picture_buffer_is_filled(self):
        import numpy as np
        from rootless.mumu_ipc import MuMuIpcClient
        good = np.zeros((20, 10, 4), np.uint8)
        for bad in (good[:, ::2], np.zeros((20, 10, 4), np.float32), np.zeros((20, 10, 3), np.uint8), np.zeros((20, 40), np.uint8)):
            with self.assertRaises(ValueError):
                MuMuIpcClient.capture_into(None, bad)
        locked = good.copy()
        locked.flags.writeable = False
        with self.assertRaises(ValueError):
            MuMuIpcClient.capture_into(None, locked)

    def test_the_end_of_a_touch_is_never_dropped(self):
        self.assertTrue(S.worth_replaying("move", S.MOVES_WAITING))
        self.assertFalse(S.worth_replaying("move", S.MOVES_WAITING + 1))
        for kind in ("down", "up"):
            self.assertTrue(S.worth_replaying(kind, 10 ** 6))
        src = (A.UI_DIR.parent / "phone_screen.py").read_text("utf-8")
        self.assertNotIn("put_nowait", src)
        self.assertIn("os._exit(code)", src)


class ReviewTest(PhoneCase):
    """What the review of the page found."""

    def test_scripts_keep_their_type_whatever_windows_says(self):
        with mock.patch.object(P.mimetypes, "guess_type", lambda name: ("text/plain", None)):      # some PCs: ".js" is plain text
            for path, kind in (("/i18n.js", "text/javascript"), ("/phone.js", "text/javascript"), ("/phone.css", "text/css"),
                               ("/lang/es.js", "text/javascript"), ("/lang/zh.js", "text/javascript"),
                               ("/assets/light_logo.jpg", "image/jpeg")):
                code, _, r = self.ask("GET", path, inside=False)
                self.assertEqual((code, r.getheader("Content-Type"), r.getheader("X-Content-Type-Options")), (200, kind, "nosniff"), path)

    def test_the_phone_never_gets_the_small_window_nor_the_question_about_sharing(self):
        for name in ("init", "settings"):
            cfg = json.loads(self.ask("POST", "/api/" + name, [])[1])["cfg"]
            self.assertEqual((cfg["compact"], cfg["telemetry_prompted"], cfg["lang"]), (False, True, "es"), name)
        self.assertEqual((self.api._cfg["compact"], self.api._cfg["telemetry_prompted"]), (True, False))      # the PC's own are untouched
        for key in ("telemetry", "telemetry_prompted"):
            self.assertEqual(json.loads(self.ask("POST", "/api/set_cfg", [key, True])[1]), {"ok": False})
        self.assertEqual(self.api.done, [])

    def test_a_language_from_a_damaged_settings_file_is_not_written_into_the_page(self):
        self.api._cfg["lang"] = 'es"><script>alert(1)</script>'
        page = self.ask("GET", "/", inside=False)[1]
        self.assertIn(b'data-lang="en"', page)
        self.assertNotIn(b"alert(1)", page)

    def test_the_page_where_the_key_is_typed_comes_in_the_language_of_the_pc(self):
        for code in ("es", "zh"):
            self.api._cfg["lang"] = code
            page = self.ask("GET", "/", inside=False)[1].decode("utf-8")
            self.assertIn(f'data-lang="{code}"', page)
            self.assertIn(f'<script src="lang/{code}.js"></script>', page)
            words = self.ask("GET", f"/lang/{code}.js", inside=False)[1].decode("utf-8")
            self.assertIn(f"LIGHT_LANGS || {{}}).{code} = {{", words)
            for text in ("Enter", "Wrong key", "Type the key shown on the computer: Setup & settings › Phone"):
                self.assertIn(f'"{text}": "', words, code)

    def test_a_missing_screen_program_is_said_not_a_dropped_connection(self):
        self.srv.screen._command = lambda: (["no-such-program-of-light"], {})
        code, body, _ = self.ask("GET", "/screen?after=0")
        self.assertEqual(code, 503)
        self.assertIn("could not start", json.loads(body)["error"])

    def test_a_phone_that_is_in_proves_the_firewall_open(self):
        self.assertFalse(self.srv.reached())
        self.ask("POST", "/api/poll", [0])                 # this PC itself: proves nothing
        self.assertFalse(self.srv.reached())
        self.srv._seen["192.168.1.77"] = P.time.monotonic()
        with mock.patch.object(P, "own_addresses", lambda: ["192.168.1.10", "192.168.56.1"]):
            self.assertTrue(self.srv.reached())
            self.srv._seen = {"192.168.1.10": P.time.monotonic(), "192.168.56.1": P.time.monotonic()}
            self.assertFalse(self.srv.reached())           # this PC's own browser, through any of its addresses

    def test_with_the_home_wifi_only_a_device_of_the_wifi_proves_it(self):
        with mock.patch.object(P, "own_addresses", lambda: []):
            for wifi, ip, proves in ((False, "100.101.102.103", True), (True, "100.101.102.103", False), (True, "192.168.1.77", True)):
                self.srv.wifi, self.srv._seen = wifi, {ip: P.time.monotonic()}
                self.assertIs(self.srv.reached(), proves, (wifi, ip))

    def test_closing_the_page_ends_the_connections_a_browser_keeps(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        self.addCleanup(c.close)
        c.request("GET", "/", headers={"Host": f"127.0.0.1:{self.srv.port}"})
        self.assertEqual(c.getresponse().read()[:9].lower(), b"<!doctype")
        sock = c.sock
        self.assertIsNotNone(sock)                         # kept open for the next question, as a browser does
        self.srv.close()
        sock.settimeout(3)
        try:
            self.assertEqual(sock.recv(1), b"")            # ended at once, not after the 30 s of a silent connection
        except ConnectionError:
            pass

    def test_the_page_on_the_phone(self):
        js, css = (A.UI_DIR / "phone.js").read_text("utf-8"), (A.UI_DIR / "phone.css").read_text("utf-8")
        self.assertIn('history.replaceState(null, "", "/")', js)           # the key does not stay in the address
        self.assertIn("AbortSignal.timeout", js)
        self.assertIn('"Only during a match"', js)
        for rule in css.split("}"):                         # a browser without :has() must still hide the PC's own buttons
            if "#st-phone" in rule:
                self.assertNotIn(":has(", rule)
        self.assertIn("[data-sw=telemetry]", css)


class KeyTest(unittest.TestCase):
    """The key lives in the settings file, which an antivirus or OneDrive can close to us for a moment."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "launcher_prefs.json"
        patch = mock.patch.object(A.L, "PREFS_PATH", self.path)
        patch.start()
        self.addCleanup(patch.stop)
        self.api = A.Api.__new__(A.Api)
        self.api._cfg, self.api._unsaved, self.api._world_models = dict(A.DEFAULT_CFG), set(), {}
        self.logs = []
        self.api._log = lambda text, tag="raw": self.logs.append(text)
        self.addCleanup(lambda: self.api._phone and self.api._phone.close())

    def saved(self):
        return json.loads(self.path.read_text("utf-8")).get("phone")

    def test_one_key_kept_and_read_back(self):
        key, secret = self.api._phone_key()
        self.assertEqual(self.saved(), {"key": key, "secret": secret})
        self.assertEqual(self.api._phone_key(), (key, secret))
        again = A.Api.__new__(A.Api)                       # Light AI started again
        again._cfg, again._unsaved, again._world_models, again._log = dict(A.DEFAULT_CFG), set(), {}, self.api._log
        self.assertEqual(again._phone_key(), (key, secret))

    def test_a_settings_file_closed_for_a_moment_never_makes_another_key(self):
        key, secret = self.api._phone_key()
        with mock.patch.object(A.Api, "_read_prefs", staticmethod(lambda: None)):
            for _ in range(3):
                self.assertEqual(self.api._phone_key(), (key, secret))
            fresh = A.Api.__new__(A.Api)                   # started while the file was closed: a key for this run only
            fresh._cfg, fresh._unsaved, fresh._world_models, fresh._log = dict(A.DEFAULT_CFG), set(), {}, self.api._log
            mine = fresh._phone_key()
            self.assertEqual(fresh._phone_key(), mine)
        self.assertEqual(self.saved(), {"key": key, "secret": secret})     # the saved one was not replaced
        self.assertTrue(any("could not be saved" in t for t in self.logs))

    def test_the_window_shows_the_key_the_server_uses_and_a_new_key_really_ends_the_old_one(self):
        self.api._cfg["phone_on"] = True
        self.api._phone_screen_command = lambda: ([sys.executable, "-c", "pass"], {})
        with mock.patch.object(P, "PORT", 0), mock.patch.object(A.PF, "now", lambda port, wifi=False: "closed"):
            real = P.PhoneServer
            with mock.patch.object(P, "PhoneServer", lambda *a, **k: real(*a, **{**k, "port": 0, "host": "127.0.0.1"})):
                self.api._phone_apply()
                old = self.api._phone.guard
                shown = self.api.phone_status()
                self.assertEqual(shown["key"].replace("-", ""), old.key)
                self.assertEqual(shown["firewall"], "closed")
                with mock.patch.object(A.Api, "_read_prefs", staticmethod(lambda: None)):       # even when it cannot be saved
                    after = self.api.phone_new_key()
                new = self.api._phone.guard
        self.assertNotEqual(new.key, old.key)
        self.assertNotEqual(new.secret, old.secret)
        self.assertEqual(after["key"].replace("-", ""), new.key)
        self.assertFalse(new.knows(f"{P.COOKIE}={old.secret}"))

    def start(self, firewall):
        """Light AI's own start of the page, with a made-up firewall; returns the addresses it listened on."""
        hosts, real = [], P.PhoneServer
        self.firewall = firewall
        self.api._cfg["phone_on"] = True
        self.api._phone_screen_command = lambda: ([sys.executable, "-c", "pass"], {})

        def server(*a, **k):
            hosts.append((k["host"], k["wifi"]))
            out = real(*a, **{**k, "port": 0, "host": "127.0.0.1"})      # the test itself never listens to the network
            out.waiting = k["host"] != "0.0.0.0"
            return out
        for p in (mock.patch.object(P, "PhoneServer", server), mock.patch.object(A.PF, "now", lambda port, wifi=False: self.firewall),
                  mock.patch.object(A.PF, "run_as_admin", side_effect=AssertionError("never in a test"))):
            p.start()
            self.addCleanup(p.stop)
        self.api._phone_apply()
        return hosts

    def test_nothing_listens_to_the_network_before_the_firewall_has_its_rule(self):
        # else Windows asks its own question, and "Allow access" there opens every port to every address
        hosts = self.start("closed")
        self.assertEqual(hosts, [("127.0.0.1", False)])
        self.assertTrue(self.api.phone_status()["waiting"])

        def open_it(port, wifi):
            self.firewall = "open"
            return {"ok": True, "why": "", "firewall": "open"}
        with mock.patch.object(A.PF, "open_it", open_it):
            self.assertTrue(self.api.phone_firewall()["ok"])
        self.assertEqual(hosts[-1], ("0.0.0.0", False))
        shown = self.api.phone_status()
        self.assertEqual((shown["waiting"], shown["firewall"]), (False, "open"))

    def test_a_no_to_windows_keeps_it_closed_and_a_rule_made_elsewhere_is_seen(self):
        hosts = self.start("closed")
        with mock.patch.object(A.PF, "open_it", lambda port, wifi: {"ok": False, "why": "cancelled", "firewall": "closed"}):
            self.assertEqual(self.api.phone_firewall()["why"], "cancelled")
        self.assertEqual(len(hosts), 1)
        self.assertFalse(self.api.phone_status()["no_rule"])
        self.firewall, self.api._phone_fw = "open", (0.0, "")
        self.assertFalse(self.api.phone_status()["waiting"])
        self.assertEqual([h for h, _ in hosts], ["127.0.0.1", "0.0.0.0"])

    def test_where_no_rule_can_be_made_the_page_opens_all_the_same(self):
        hosts = self.start("closed")
        with mock.patch.object(A.PF, "open_it", lambda port, wifi: {"ok": False, "why": "failed", "firewall": "closed"}):
            self.assertEqual(self.api.phone_firewall()["why"], "failed")
        self.assertEqual(hosts[-1], ("0.0.0.0", False))
        shown = self.api.phone_status()
        self.assertEqual((shown["waiting"], shown["firewall"], shown["no_rule"]), (False, "closed", True))

    def test_other_states_of_the_firewall_listen_at_once(self):
        for state in ("open", "wide", "blocked", ""):          # "": a Mac, or a firewall that cannot be read
            with self.subTest(state):
                self.assertEqual(self.start(state)[-1], ("0.0.0.0", False))
                self.assertEqual(self.api.phone_status()["firewall"], state)

    def test_the_wifi_switch_starts_the_page_again(self):
        hosts = self.start("open")
        self.api._online, self.api._running = mock.Mock(), lambda: False
        first = self.api._phone
        for value in (True, False):
            self.assertEqual(self.api.set_cfg("phone_wifi", value)["value"], value)
            self.assertEqual(hosts[-1], ("0.0.0.0", value))
            self.assertEqual(self.api._phone.http.wifi, value)
        self.assertIsNot(self.api._phone, first)
        self.assertFalse(first.guard.secret)                   # a device that was in through the old one is out
        self.assertTrue(self.api._cfg["phone_on"])

    def test_a_new_key_that_could_not_be_saved_is_saved_with_the_next_setting(self):
        old = self.api._phone_key()
        with mock.patch.object(A.Api, "_read_prefs", staticmethod(lambda: None)):
            new = self.api._phone_key(new=True)
        self.assertEqual(self.saved(), dict(zip(("key", "secret"), old)))      # the file was closed to us
        self.assertTrue(self.api._save_prefs(changed="matches"))               # any later change of a setting
        self.assertEqual(self.saved(), dict(zip(("key", "secret"), new)))
        again = A.Api.__new__(A.Api)                       # Light AI started again: the old key does not come back
        again._cfg, again._unsaved, again._world_models, again._log = dict(A.DEFAULT_CFG), set(), {}, self.api._log
        self.assertEqual(again._phone_key(), new)

    def test_play_on_the_pc_and_on_the_phone_at_nearly_the_same_moment(self):
        calls = []
        api = A.Api.__new__(A.Api)
        api._starting, api._ai_proc = False, None
        api.start_ai = lambda: calls.append("start") or setattr(api, "_starting", True) or {"ok": True}
        api.stop_ai = lambda: calls.append("stop") or setattr(api, "_starting", False) or {"ok": True}
        api.toggle_ai()
        api.toggle_ai()                                    # the other device, a moment later
        self.assertEqual(calls, ["start"])
        api._play_at -= 5                                  # later: a real STOP
        api.toggle_ai()
        self.assertEqual(calls, ["start", "stop"])

    def test_a_start_that_fails_keeps_the_setting_unless_the_player_just_asked(self):
        self.api._cfg["phone_on"] = True
        with mock.patch.object(P, "PhoneServer", mock.Mock(side_effect=OSError("no free port"))):
            self.api._phone_apply()
            self.assertTrue(self.api._cfg["phone_on"])     # at the start of Light AI: still chosen
            self.assertIn("no free port", self.api.phone_status()["error"])
            self.api._phone_apply(by_user=True)
            self.assertFalse(self.api._cfg["phone_on"])    # the switch goes back off under the finger

    def test_two_writers_do_not_drop_each_other(self):
        import threading
        self.api._phone_key()
        errors = []

        def write(i):
            try:
                for _ in range(15):
                    self.api._save_prefs(**{f"k{i}": i})
            except Exception as err:
                errors.append(err)
        threads = [threading.Thread(target=write, args=(i,)) for i in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        disk = json.loads(self.path.read_text("utf-8"))
        self.assertEqual([disk.get(f"k{i}") for i in range(4)], [0, 1, 2, 3])
        self.assertEqual(len(disk["phone"]["key"]), 8)


class RulesTest(unittest.TestCase):
    def test_only_home_and_tailscale(self):
        for ip in ("192.168.1.7", "10.0.0.5", "172.20.0.3", "100.101.102.103", "127.0.0.1"):
            self.assertTrue(P.allowed_address(ip), ip)
        for ip in ("8.8.8.8", "172.32.0.1", "100.128.0.1", "::1", "", "x"):
            self.assertFalse(P.allowed_address(ip), ip)
        for host in ("10.0.0.5:8790", "my-pc:8790", "my-pc.tail1234.ts.net:8790", "localhost"):
            self.assertTrue(P.allowed_host(host), host)
        for host in ("evil.example.com:8790", "8.8.8.8:8790", "", "[::1]:8790"):
            self.assertFalse(P.allowed_host(host), host)

    def test_off_by_default_and_the_key_never_reaches_a_page(self):
        self.assertIs(A.DEFAULT_CFG["phone_on"], False)
        self.assertFalse({"key", "secret", "phone"} & set(A.DEFAULT_CFG))
        self.assertRegex(P.new_key(), r"^[A-Z2-9]{8}$")
        self.assertNotEqual(P.new_key(), P.new_key())

    def test_all_the_wrong_keys_together(self):
        t = [0.0]
        g = P.Guard("ABCD2345", "s" * 40, clock=lambda: t[0])
        for i in range(P.TRIES_ALL):
            g.enter(f"10.0.{i}.1", "no")
        self.assertGreater(g.wait_s("10.9.9.9"), 0)
        t[0] = P.WAIT_S + 1
        self.assertEqual(g.wait_s("10.9.9.9"), 0)
        self.assertFalse(P.Guard("", "").enter("10.0.0.1", ""))

    def test_the_phone_page_fits_the_real_page(self):
        js, html = (A.UI_DIR / "phone.js").read_text("utf-8"), (A.UI_DIR / "index.html").read_text("utf-8")
        ids = set(re.findall(r'id="([\w-]+)"', html + (A.UI_DIR / "phone.html").read_text("utf-8")))
        self.assertEqual(set(re.findall(r'\$\("([\w-]+)"\)', js)) - ids, set())


class FirewallTest(unittest.TestCase):
    EXE = r"C:\Program Files\Light AI\LightAI.exe"
    HEAD = "v2.33|Active=TRUE|Dir=In|Protocol=6|App=c:\\program files\\light ai\\lightai.exe|"
    OURS = HEAD + "Action=Allow|LPort2_10=8790-8799|RA4=LocalSubnet|RA4=100.64.0.0/255.192.0.0|RA6=LocalSubnet|Name=x|"

    def state(self, *rules, port=8790):
        return F.state(list(rules), self.EXE, port, wifi=True)

    def test_only_what_was_chosen(self):
        mine = self.OURS.replace("RA4=LocalSubnet|", "").replace("RA6=LocalSubnet|", "")      # what the button makes without the home Wi-Fi
        self.assertEqual(F.state([mine], self.EXE, 8790), "open")
        self.assertEqual(F.state([mine], self.EXE, 8790, wifi=True), "closed")
        self.assertEqual(F.state([self.OURS], self.EXE, 8790), "wide")                       # the Wi-Fi was allowed before
        self.assertEqual(F.state([], self.EXE, 8790), "closed")
        # "Allow access" in the question of Windows: a TCP and a UDP rule, every port, every address, one kind of network
        for proto in ("6", "17"):
            asked = f"v2.32|Action=Allow|Active=TRUE|Dir=In|Protocol={proto}|Profile=Public|App=C:\\Program Files\\Light AI\\lightai.exe|Name=lightai.exe|Defer=User|"
            for wifi in (False, True):
                self.assertEqual(F.state([mine, asked], self.EXE, 8790, wifi=wifi), "wide", (proto, wifi))
                self.assertEqual(F.state([asked], self.EXE, 8790, wifi=wifi), "wide")
            self.assertEqual(F.state([mine, asked.replace("TRUE", "FALSE")], self.EXE, 8790), "open")      # switched off by the button
            self.assertEqual(F.state([mine, asked.replace("Dir=In", "Dir=Out")], self.EXE, 8790), "open")
            self.assertEqual(F.state([mine, asked.replace("lightai.exe|Name", "other.exe|Name")], self.EXE, 8790), "open")
        block = self.HEAD + "Action=Block|Profile=Public|"
        self.assertEqual(F.state([mine, asked, block], self.EXE, 8790), "blocked")
        python = r"C:\Python312\python.exe"                       # from the source code: its rules may serve another program
        self.assertEqual(F.state([mine.replace(r"c:\program files\light ai\lightai.exe", python),
                                  asked.replace(r"C:\Program Files\Light AI\lightai.exe", python)], python, 8790), "open")
        lan = "v2.33|Active=TRUE|Dir=In|Protocol=6|Action=Block|LPort=8790|RA4=LocalSubnet|"
        self.assertEqual((F.state([mine, lan], self.EXE, 8790), F.state([self.OURS, lan], self.EXE, 8790, wifi=True)), ("open", "blocked"))

    def test_reads_the_rules(self):
        self.assertEqual(self.state(), "closed")
        self.assertEqual(self.state(self.OURS), "open")
        self.assertEqual(self.state(self.OURS, port=9000), "closed")
        self.assertEqual(self.state(self.OURS.replace("TRUE", "FALSE")), "closed")
        self.assertEqual(self.state(self.OURS.replace("lightai.exe", "other.exe")), "closed")
        self.assertEqual(self.state(self.OURS.replace("RA4=100.64.0.0/255.192.0.0|", "")), "closed")       # home only
        self.assertEqual(self.state(self.HEAD + "Action=Allow|Profile=Private|"), "wide")                   # every port, every address
        self.assertEqual(self.state(self.HEAD + "Action=Allow|Profile=Private|Profile=Public|Defer=User|"), "wide")
        self.assertEqual(self.state(self.OURS, self.HEAD + "Action=Block|Profile=Public|"), "blocked")      # "Cancel" pressed once

    def test_what_forbids_it_for_every_program(self):
        every = "v2.33|Active=TRUE|Dir=In|Protocol=6|Action=Block|"
        self.assertEqual(self.state(self.OURS, every + "LPort=8790|"), "blocked")
        self.assertEqual(self.state(self.OURS, every), "blocked")
        self.assertEqual(self.state(self.OURS, every + "LPort=445|"), "open")                    # another port
        self.assertEqual(self.state(self.OURS, every + "LPort=8790|RA4=203.0.113.9|"), "open")      # bans one outside address only
        self.assertEqual(self.state(self.OURS, every + "LPort=8790|RA4=LocalSubnet|"), "blocked")
        self.assertEqual(self.state(self.OURS, self.HEAD + "Action=Block|RA4=203.0.113.9|"), "blocked")      # ours by name: said, to be safe
        self.assertEqual(self.state(self.OURS, every + "LPort=8790|Svc=other|"), "open")         # narrowed to something else
        self.assertEqual(self.state(self.OURS, self.HEAD + "Action=Block|Profile=Domain|"), "open")     # company networks only
        on, off, strict = (1, 0), (0, 0), (1, 1)
        both = lambda a, b: {"StandardProfile": a, "PublicProfile": b}
        self.assertEqual(F.state([self.OURS], self.EXE, 8790, both(on, on), wifi=True), "open")
        self.assertEqual(F.state([self.OURS], self.EXE, 8790, both(strict, strict), wifi=True), "blocked")      # "block all incoming connections"
        self.assertEqual(F.state([self.OURS], self.EXE, 8790, both(on, strict), wifi=True), "open")         # only on the other kind of network
        self.assertEqual(F.state([self.OURS], self.EXE, 8790, both(off, strict), wifi=True), "blocked")
        self.assertEqual(F.state([], self.EXE, 8790, both(off, off), wifi=True), "open")                    # the firewall is off
        self.assertEqual(F.state([], self.EXE, 8790, both(on, off), wifi=True), "closed")

    def test_the_rule_is_made_before_anything_is_switched_off(self):
        s = F.script(self.EXE)
        self.assertLess(s.index("New-NetFirewallRule"), s.index("Disable-NetFirewallRule"))
        self.assertIn("-in 'TCP','Any'", s)
        curly = F.script("C:\\Users\\a\\Jeux d\u2019Ami\\LightAI.exe")
        self.assertIn("d\u2019\u2019Ami", curly)             # PowerShell ends a text at this apostrophe too
        self.assertEqual(curly.count("\u2019"), 6)

    def test_the_rule_is_narrow_and_safe_to_run(self):
        s = F.script(r"C:\Users\O'Neil\LightAI.exe")
        self.assertIn("LightAI.exe' -RemoteAddress 100.64.0.0/10 -Profile Any", s)
        self.assertEqual(s.count("-eq 'Allow'"), 1)
        self.assertIn("$_.Name -ne 'LightAI-Phone'", s)
        self.assertIn("-contains 'LocalSubnet'", s)
        self.assertEqual((s.count("{"), s.count("{{")), (s.count("}"), 0))
        for wifi in (False, True):                          # Python's own rules are never touched
            self.assertNotIn("-eq 'Allow'", F.script(r"C:\Python312\python.exe", wifi))
        s = F.script(r"C:\Users\O'Neil\LightAI.exe", wifi=True)
        self.assertNotIn("-contains 'LocalSubnet'", s)
        self.assertIn("-Program 'C:\\Users\\O''Neil\\LightAI.exe' -RemoteAddress LocalSubnet,100.64.0.0/10", s)
        self.assertIn("-LocalPort 8790-8799", s)
        self.assertNotIn('"', s)
        self.assertEqual(F.PORTS, (P.PORT, P.PORT + 9))

    def test_says_what_happened(self):
        self.assertEqual(F.open_it(8790, run=lambda c: "", check=lambda p, w: "open"), {"ok": True, "why": "", "firewall": "open"})
        self.assertEqual(F.open_it(8790, run=lambda c: "cancelled", check=lambda p, w: "closed")["why"], "cancelled")
        self.assertEqual(F.open_it(8790, run=lambda c: "", check=lambda p, w: "closed")["why"], "failed")

    @unittest.skipUnless(sys.platform == "win32", "Windows")
    def test_runs_powershell_and_reads_its_answer(self):
        self.assertEqual(F.run_as_admin("exit 0", verb="open"), "")
        self.assertEqual(F.run_as_admin("exit 3", verb="open"), "failed")
        self.assertIn(F.now(8790), ("open", "closed", "blocked", "wide"))


class QrTest(unittest.TestCase):
    def test_known_values(self):
        data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
        self.assertEqual(Q.error_bytes(data, 10), [196, 35, 39, 119, 235, 215, 231, 226, 93, 23])
        self.assertEqual(Q.format_bits(0), 0b111011111000100)
        self.assertEqual(len(Q.matrix("http://192.168.1.100:8790/#k=ABCD2345")), 29)
        with self.assertRaises(ValueError):
            Q.matrix("x" * 107)


class FakeMuMu:
    def __init__(self):
        self.done = []

    def display_size(self):
        return 900, 2000

    def touch_down(self, x, y):
        self.done.append((x, y))

    def touch_up(self):
        self.done.append("up")


class PictureTest(unittest.TestCase):
    def test_upright_smaller_and_the_same_colours(self):
        import io
        import numpy as np
        from PIL import Image
        raw = np.zeros((2000, 900, 4), np.uint8)               # MuMu: bottom row first
        raw[:1000] = (0, 0, 250, 255)
        raw[1000:] = (250, 100, 0, 255)
        for quality, (div, _q, _fps) in S.QUALITY.items():
            im = Image.open(io.BytesIO(S.picture(S.shrink(raw, div), quality)))
            self.assertEqual(im.size, (900 // div, 2000 // div))
            for y, colour in ((10, (250, 100, 0)), (im.height - 10, (0, 0, 250))):
                for got, wanted in zip(im.getpixel((20, y)), colour):
                    self.assertLess(abs(got - wanted), 12, quality)

    def test_two_points_are_averaged(self):
        import numpy as np
        raw = np.random.default_rng(1).integers(0, 256, (8, 6, 4), np.uint8)
        up = raw[::-1].astype(int)
        small = S.shrink(raw, 2).view(np.uint8).reshape(4, 3, 4)
        self.assertTrue((small == (up[::2, ::2] + up[1::2, 1::2]) // 2).all())


class FingerTest(unittest.TestCase):
    def setUp(self):
        self.t, self.mumu = [0.0], FakeMuMu()
        self.finger = S.Finger(self.mumu, clock=lambda: self.t[0], sleep=lambda s: self.t.__setitem__(0, self.t[0] + s))

    def test_tap_and_drag(self):
        self.finger.event("down", 0.5, 0.5)
        self.finger.event("up", 0.5, 0.5)
        self.assertGreaterEqual(self.t[0], S.TAP_S)
        for e in (("down", 0, 0), ("move", 1, 1, 9), ("up", 1, 1)):
            self.finger.event(*e)
        self.assertEqual(self.mumu.done, [(450, 1000), "up", (0, 0), (899, 1999), "up"])

    def test_a_slide_is_replayed_at_its_own_speed_without_falling_behind(self):
        self.finger.event("down", 0, 0)
        start = self.t[0]
        for i in range(10):
            self.t[0] += 0.006                              # what the touch itself took on the PC
            self.finger.event("move", i / 10, i / 10, 8)
        self.assertAlmostEqual(self.t[0] - start, 10 * 0.008, places=6)      # 8 ms each as on the phone, not 14

    def test_a_finger_is_lifted_when_something_goes_wrong(self):
        src = (A.UI_DIR.parent / "phone_screen.py").read_text("utf-8")
        self.assertIn("finger.client.touch_up()", src)

    def test_the_ai_starts_while_the_finger_is_down(self):
        self.finger.event("down", 0.5, 0.5)
        self.finger.event("cancel", 0, 0)
        self.assertEqual(self.mumu.done, [(450, 1000), "up"])
        self.finger.event("cancel", 0, 0)                  # no finger: nothing
        self.assertEqual(self.mumu.done, [(450, 1000), "up"])

    def test_a_lost_phone_does_not_hold_the_finger_down(self):
        self.finger.event("down", 0.1, 0.1)
        self.finger.check()
        self.assertNotIn("up", self.mumu.done)
        self.t[0] += S.HELD_S + 0.1
        self.finger.check()
        self.assertEqual(self.mumu.done[-1], "up")
        self.finger.event("move", 0.2, 0.2)
        self.assertEqual(self.mumu.done[-1], "up")


if __name__ == "__main__":
    unittest.main()
