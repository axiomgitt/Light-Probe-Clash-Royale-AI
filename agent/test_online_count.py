"""Tests of the "players online" signal: a small server on this PC, nothing goes to the Internet."""
from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import online_count as OC


class OnlineCountTest(unittest.TestCase):
    def setUp(self):
        self.got, self.status, self.answer = [], 200, b'{"ok":true,"online":42}'
        test = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.got.append((self.path, self.headers["Content-Type"], json.loads(body)))
                self.reply()

            def do_GET(self):
                test.got.append((self.path, None, None))
                self.reply()

            def reply(self):
                self.send_response(test.status)
                self.end_headers()
                self.wfile.write(test.answer)

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/online"
        self.on, self.playing, self.sharing = True, False, False

    def signal(self):
        return OC.OnlineSignal("1.6.0", lambda: self.on, lambda: self.playing, self.url, lambda: self.sharing)

    def test_only_these_four_things_are_sent(self):
        s = self.signal()
        self.assertEqual(s.once(), OC.EVERY_S)
        self.playing = self.sharing = True
        s.once()
        (path, kind, a), (_, _, b) = self.got
        self.assertEqual((path, kind), ("/v1/online", "application/json"))
        self.assertEqual({k: v for k, v in a.items() if k != "id"}, {"version": "1.6.0", "playing": False, "sharing": False})
        self.assertRegex(a["id"], r"^[0-9a-f]{32}$")
        self.assertEqual((a["id"], b["playing"], b["sharing"]), (b["id"], True, True))       # the same opening counts once
        self.signal().once()
        self.assertNotEqual(self.got[2][2]["id"], a["id"])               # another opening cannot be linked to it

    def test_the_number_shown(self):
        s = self.signal()
        self.assertIsNone(s.online)
        s.once()
        self.assertEqual(s.online, 42)
        self.status = 500
        s.once()
        self.assertEqual(s.online, 42)            # one lost answer
        s.once()
        self.assertIsNone(s.online)
        self.status = 200
        for self.answer in (b"", b"[]", b"{}", b'{"online":"5"}', b'{"online":-1}', b'{"online":true}', b'{"online":1e9}'):
            self.assertIsNone(OC.ask(self.url)[1], self.answer)

    def test_not_counted_only_asks(self):
        self.on = False
        s = self.signal()
        s.once()
        self.assertEqual((self.got, s.online), ([("/v1/online", None, None)], 42))

    def test_the_switch_counts_at_once(self):
        self.on, s, came = False, self.signal(), threading.Event()
        first = s.once
        s.once = lambda: (first(), came.set())[0]
        s.start()
        self.assertTrue(came.wait(5))
        came.clear()
        self.on = True
        s.changed()
        self.assertTrue(came.wait(5))
        self.assertEqual([g[1] for g in self.got], [None, "application/json"])

    def test_problems_are_silent(self):
        self.status = 404
        self.assertEqual(self.signal().once(), OC.NO_SERVER_S)           # a server that does not count yet
        self.status = 500
        self.assertEqual(self.signal().once(), OC.EVERY_S)
        for self.url in ("http://example.com/v1/online", "ftp://x/"):
            self.assertEqual(self.signal().once(), OC.NO_SERVER_S)
        self.url = "http://127.0.0.1:9/v1/online"
        self.assertEqual(self.signal().once(), OC.EVERY_S)
        self.assertTrue(OC.DEFAULT_URL.startswith("https://"))


if __name__ == "__main__":
    unittest.main()
