"""Phone page: who may enter, what a phone may do, and a finger that is never left down on the game."""
import http.client
import json
import re
import sys
import unittest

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
        self._cfg, self.done = {"lang": "es", "phone_touch": True}, []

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


class ServerTest(unittest.TestCase):
    KEY, SECRET = "ABCD2345", "s" * 43

    def setUp(self):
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
        return r.status, r.read(), r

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
        for key in P.PC_ONLY_CFG:
            self.assertEqual(json.loads(self.ask("POST", "/api/set_cfg", [key, False])[1]), {"ok": False})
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

    def test_a_connection_left_open_says_nothing_once_closed(self):
        """Phone page off and on again: the phone must find the new page, not be asked for its key by the old one."""
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        self.addCleanup(c.close)
        h = {"Host": self.host, "Cookie": f"{P.COOKIE}={self.SECRET}"}
        c.request("GET", "/", None, h)
        self.assertIn(b"phone.js", c.getresponse().read())
        self.srv.close()
        with self.assertRaises((http.client.RemoteDisconnected, ConnectionError)):
            c.request("GET", "/", None, h)
            c.getresponse()

    def test_closed_means_closed(self):
        self.ask("GET", "/screen?after=0")
        proc = self.srv.screen._proc
        self.srv.close()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(self.srv.guard.knows(f"{P.COOKIE}={self.SECRET}"))
        self.assertFalse(self.srv.guard.knows(f"{P.COOKIE}="))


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
        return F.state(list(rules), self.EXE, port)

    def test_reads_the_rules(self):
        self.assertEqual(self.state(), "closed")
        self.assertEqual(self.state(self.OURS), "open")
        self.assertEqual(self.state(self.OURS, port=9000), "closed")
        self.assertEqual(self.state(self.OURS.replace("TRUE", "FALSE")), "closed")
        self.assertEqual(self.state(self.OURS.replace("lightai.exe", "other.exe")), "closed")
        self.assertEqual(self.state(self.OURS.replace("RA4=100.64.0.0/255.192.0.0|", "")), "closed")       # home only
        self.assertEqual(self.state(self.HEAD + "Action=Allow|Profile=Private|"), "closed")                 # most home Wi-Fi is "public"
        self.assertEqual(self.state(self.HEAD + "Action=Allow|Profile=Private|Profile=Public|Defer=User|"), "open")
        self.assertEqual(self.state(self.OURS, self.HEAD + "Action=Block|Profile=Public|"), "blocked")      # "Cancel" pressed once

    def test_the_rule_is_narrow_and_safe_to_run(self):
        s = F.script(r"C:\Users\O'Neil\LightAI.exe")
        self.assertIn("-Program 'C:\\Users\\O''Neil\\LightAI.exe' -RemoteAddress LocalSubnet,100.64.0.0/10", s)
        self.assertIn("-LocalPort 8790-8799", s)
        self.assertNotIn('"', s)
        self.assertEqual(F.PORTS, (P.PORT, P.PORT + 9))

    def test_says_what_happened(self):
        self.assertEqual(F.open_it(8790, run=lambda c: "", check=lambda p: "open"), {"ok": True, "why": "", "firewall": "open"})
        self.assertEqual(F.open_it(8790, run=lambda c: "cancelled", check=lambda p: "closed")["why"], "cancelled")
        self.assertEqual(F.open_it(8790, run=lambda c: "", check=lambda p: "closed")["why"], "failed")

    @unittest.skipUnless(sys.platform == "win32", "Windows")
    def test_runs_powershell_and_reads_its_answer(self):
        self.assertEqual(F.run_as_admin("exit 0", verb="open"), "")
        self.assertEqual(F.run_as_admin("exit 3", verb="open"), "failed")
        self.assertIn(F.now(8790), ("open", "closed", "blocked"))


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
