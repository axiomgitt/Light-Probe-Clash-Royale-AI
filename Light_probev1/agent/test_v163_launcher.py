"""Tests of the window's fixes of v1.6.3. No MuMu, no Internet, no real window."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import light_app as A
import light_launcher as L
import session_rules as SR
import updater as UP

HTML = (Path(A.__file__).resolve().parent / "ui" / "index.html").read_text("utf-8")


class Proc:
    """A bridge: says its lines, then ends with this code (or waits for the test)."""
    def __init__(self, lines=(), code=0, hold=False):
        self.said, self.lines, self.code, self.done = [], list(lines), code, threading.Event()
        self.stdin = SimpleNamespace(write=self.said.append, flush=lambda: None)
        if not hold:
            self.done.set()

    @property
    def stdout(self):
        yield from (x + "\n" for x in self.lines)
        self.done.wait(5)

    def poll(self): return self.code if self.done.is_set() else None
    def wait(self, *_a, **_k): self.done.wait(5); return self.code
    def terminate(self): self.done.set()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, value in (("RUNS_DIR", self.dir / "runs"), ("MODELE_DIR", self.dir / "modele"),
                            ("PREFS_PATH", self.dir / "launcher_prefs.json"), ("_HAS_WINSOUND", False),
                            ("detect_checkpoint_bridge", lambda p: L.BRIDGE_MASTERMIND if "mast" in Path(p).name else L.BRIDGE_LIGHT_V4),
                            ("checkpoint_problem", lambda *_: "")):
            p = mock.patch.object(L, name, value)
            p.start()
            self.addCleanup(p.stop)
        (self.dir / "runs").mkdir()
        (self.dir / "modele").mkdir()

    def app(self, *models, **cfg):
        a = object.__new__(A.Api)
        a._cfg = {**A.DEFAULT_CFG, **cfg}
        a._lock, a._logs = threading.Lock(), []
        a._world_models, a._prefs, a._unsaved = {}, {}, set()
        a._status_seq = a._session_no = a._run_games = a._run_losses = 0
        a._busy_probe = a._prepare_now = a._stop_after = a._in_match = False
        a._upd, a._upd_asset = {"state": "none"}, None
        a._all_models, a._model_stats, a._active_deck_cids, a._window = [], {}, [], None
        a._live = a._rating = a._session_t0 = None
        a._neural = {"slots": [], "active": False}
        a._status, a._online = {}, SimpleNamespace(online=None)
        a._reset_counters()
        for name in models:
            (L.MODELE_DIR / name).write_bytes(name.encode())
        a._scan_models()
        a._python_ready = lambda: True
        return a

    def play(self, a, proc):
        self.cmd = []
        with mock.patch.object(A.subprocess, "Popen", lambda cmd, **_k: self.cmd.extend(cmd) or proc):
            self.assertTrue(a.start_ai()["ok"])
            for _ in range(200):
                if a._ai_proc is proc or not a._running():
                    break
                time.sleep(0.01)
        return a

    def end(self, a, proc):
        proc.done.set()
        for _ in range(200):
            if not a._running() and a._ai_proc is None:
                return
            time.sleep(0.01)
        self.fail("the session did not end")

    def result(self, session, **d):
        p = L.RUNS_DIR / session
        p.mkdir()
        (p / "result.json").write_text(json.dumps(d), "utf-8")


class LiveSettingsTest(Base):
    @staticmethod
    def sets(proc):
        return [json.loads(x[4:]) for x in proc.said if x.startswith("set ")]

    def test_a_running_session_follows_the_change(self):
        a, proc = self.app("a.pt", gem_limit=50), Proc(hold=True)
        self.play(a, proc)
        for key, value, name in (("gem_limit", 0, "gem_limit"), ("auto", False, "autoplay"), ("matches", 3, "matches"),
                                 ("stop3", True, "stop3"), ("record_replays", False, "record_replays")):
            self.assertEqual(a.set_cfg(key, value), {"ok": True, "value": value})
            self.assertEqual(self.sets(proc)[-1], {name: value, **({"gem_limit": 0} if key == "auto" else {})})
        self.assertTrue(all(x.endswith("\n") and x.count("\n") == 1 for x in proc.said))
        a.set_cfg("tr_down", 60)                                       # a rule is sent whole
        sent = self.sets(proc)[-1]
        self.assertEqual(set(sent), set(SR.CFG_KEYS))
        self.assertEqual((SR.RuleConfig.from_cfg(sent).down, a._rating["unit"]), (60, "trophies"))
        a._rating = {"unit": "trophies", "net": -60}
        a.set_cfg("ladder", "medals")
        self.assertIsNone(a._rating)                                   # no rule on medals, and not the same count
        n = len(proc.said)
        self.assertTrue(a.set_cfg("human", False)["next_play"])        # only the next PLAY can use this one
        self.assertNotIn("next_play", a.set_cfg("sound", False))
        self.assertEqual(len(proc.said), n)
        self.end(a, proc)
        self.assertNotIn("next_play", a.set_cfg("human", True))
        a.set_cfg("gem_limit", 5)
        self.assertEqual(len(proc.said), n)

    def test_a_change_while_the_bridge_starts_is_not_lost(self):
        a, proc = self.app("a.pt", rootless=False, matches=10), Proc(hold=True)
        a._ensure_probe_ready = lambda: a.set_cfg("matches", 2)["ok"]
        self.play(a, proc)
        for _ in range(100):
            if proc.said:
                break
            time.sleep(0.01)
        self.assertEqual((self.cmd[self.cmd.index("--loop-matches") + 1], self.sets(proc)), ("10", [{"matches": 2}]))
        self.end(a, proc)

    def test_every_key_is_known_and_the_dead_switch_is_gone(self):
        self.assertFalse((set(A.LIVE_CFG) | A.NEXT_PLAY_CFG) - set(A.DEFAULT_CFG))
        self.assertFalse(set(A.LIVE_CFG) & A.NEXT_PLAY_CFG)
        a, proc = self.app("a.pt"), Proc()
        L.PREFS_PATH.write_text(json.dumps({"app": {"safe": True, "matches": 7}}), "utf-8")
        a._load_prefs()                                               # settings of an older version
        self.assertEqual((a._cfg["matches"], "safe" in a._cfg), (7, False))
        self.play(a, proc)
        self.end(a, proc)
        self.assertNotIn("--allow-unknown-semantics", self.cmd)
        self.assertNotIn('data-sw="safe"', HTML)


class ReasonTest(Base):
    def test_a_refused_play_says_why(self):
        self.assertIn("Select or import", self.app().start_ai()["error"])
        a = self.app("a.pt")
        a._busy_probe = True
        self.assertIn("being prepared", a.toggle_ai()["error"])
        a._busy_probe = False
        (L.MODELE_DIR / "a.pt").unlink()
        self.assertIn("a.pt is no longer", a.start_ai()["error"])

    def run_to_end(self, *lines, code=0, **cfg):
        a, proc = self.app("a.pt", **cfg), Proc(lines, code)
        a._tag_new_runs = lambda: None
        a._end_bridge = lambda p: p.done.set()
        self.play(a, proc)
        self.end(a, proc)
        return a._notice and a._notice["text"], [x["m"] for x in a._logs]

    def test_the_end_of_a_session_says_why(self):
        loss = json.dumps({"terminated": True, "won": False, "crowns": [0, 1]})
        self.assertEqual(self.run_to_end("AUTO STOP: trophies dropped 60 (limit 50)")[0],
                         "The AI stopped: trophies dropped 60 (limit 50)")
        text, logs = self.run_to_end(loss, loss, loss, stop3=True)
        self.assertEqual(text, "The AI stopped: 3 losses in a row.")
        self.assertFalse([x for x in logs if "by user" in x], logs)
        self.assertEqual(self.run_to_end("RuntimeError: the model is broken", code=1)[0], "The AI stopped: RuntimeError: the model is broken")
        self.assertEqual(self.run_to_end(loss)[0], "Session finished: 0W 1L")

    def test_the_probe_that_does_not_start(self):
        a = self.app("a.pt", rootless=False)
        a._ensure_probe_ready = lambda: a._log("MuMu not detected.", "err")
        a.start_ai()
        for _ in range(100):
            if a._notice:
                break
            time.sleep(0.01)
        self.assertEqual(a._notice["text"], "The AI stopped: MuMu not detected.")

    def test_stop_pressed_by_the_player_is_silent(self):
        a, proc = self.app("a.pt"), Proc(hold=True)
        a._end_bridge = lambda p: p.done.set()
        self.play(a, proc)
        a.stop_ai()
        self.end(a, proc)
        self.assertIsNone(a._notice)
        self.assertIn("Stopped by user. Bridge detached.", [x["m"] for x in a._logs])


class ModelTest(Base):
    def test_the_filter_never_changes_the_model(self):
        a = self.app("a.pt", "b.pt", "mast.pt")
        a.select_model("b.pt")
        a.set_cfg("bridge", L.BRIDGE_MASTERMIND)
        self.assertEqual((a._selected["name"], [m["name"] for m in a._filtered_models()]), ("b.pt", ["b.pt", "mast.pt"]))
        a._scan_models()
        self.assertEqual((a._selected["name"], a._cfg["bridge"]), ("b.pt", L.BRIDGE_MASTERMIND))
        a._cleanup_other_probe = lambda *_: None
        a._active_deck_cids = [1]
        a.set_world("nr")
        self.assertEqual((a._selected["name"], a._active_deck_cids), ("b.pt", []))
        a.select_model("mast.pt")
        a.set_world("cr")
        self.assertEqual(a._selected["name"], "b.pt")                  # each game keeps its own
        a.set_world("nr")
        self.assertEqual(a._selected["name"], "mast.pt")

    def test_a_model_that_is_gone_is_said_once(self):
        a = self.app("a.pt", "b.pt")
        a.select_model("b.pt")
        (L.MODELE_DIR / "b.pt").unlink()
        a._scan_models()
        a._scan_models()
        self.assertEqual((a._selected["name"], a._notice["id"]), ("a.pt", 1))
        self.assertIn("b.pt is no longer in the models folder: a.pt is selected", a._notice["text"])

    def test_the_model_that_plays_cannot_change(self):
        a, proc = self.app("a.pt", "b.pt"), Proc(hold=True)
        a.select_model("a.pt")
        self.play(a, proc)
        self.assertIn("Stop the AI first", a.select_model("b.pt")["error"])
        self.assertTrue(a.select_model("a.pt")["ok"])
        a._select_new("b.pt")                                         # a download that ends now
        (L.MODELE_DIR / "a.pt").unlink()
        a._scan_models()
        self.assertEqual(a._selected["name"], "a.pt")
        self.end(a, proc)
        self.assertTrue(a.select_model("b.pt")["ok"])

    def test_sampling_mode_is_off_where_it_does_nothing(self):
        a = self.app("a.pt", "mast.pt")
        for name, off in (("a.pt", False), ("mast.pt", True)):
            a.select_model(name)
            self.assertIs(a.poll()["mode_off"], off)


class CountTest(Base):
    def test_the_two_games_are_counted_apart(self):
        a = self.app("a.pt")
        self.result("1", game="cr", won=True, checkpoint="a.pt", terminated=True)
        self.result("2", game="nulls", won=False, checkpoint="a.pt", terminated=True)
        self.result("3", won=False, checkpoint="a.pt", terminated=True)              # old result: the table says Null's
        self.result("4", game="cr", won=None, checkpoint="a.pt", terminated=True)    # draw
        self.result("5", game="cr", won=None, checkpoint="a.pt", terminated=False)   # interrupted
        (L.RUNS_DIR / "worlds.json").write_text('{"3": "nr", "1": "nr"}', "utf-8")
        seen = {}
        for world in ("cr", "nr"):
            a._cfg["world"] = world
            h, s = a.history(), a._compute_model_stats()["a.pt"]
            seen[world] = (h["wins"], h["losses"], h["draws"], len(h["rows"]), s["wins"], s["losses"])
        self.assertEqual(seen, {"cr": (1, 0, 1, 3, 1, 0), "nr": (0, 2, 0, 2, 0, 2)})

    def test_a_session_starts_from_zero_and_counts_draws(self):
        a = self.app("a.pt")
        a._wins, a._best, a._active_deck_cids = 5, 5, [1]
        proc = Proc(['DECK_ACTIVE = [26000000]', json.dumps({"terminated": True, "won": True}), json.dumps({"terminated": True, "won": None})])
        self.play(a, proc)
        self.end(a, proc)
        s = a.poll()["session"]
        self.assertEqual((s["wins"], s["losses"], s["draws"], s["games"], s["best"]), (1, 0, 1, 2, 1))
        self.assertEqual(a._active_deck_cids, [])                     # the deck may change before the next PLAY


    def test_draws_are_in_the_lists_of_the_history(self):
        a = self.app("m.pt")
        a._all_models, a._compute_model_stats = [], dict
        for i, won in enumerate((True, False, None, None)):
            d = self.dir / "runs" / "s" / f"match_{i}"
            d.mkdir(parents=True)
            (d / "result.json").write_text(json.dumps({"won": won, "terminated": i < 3, "checkpoint": "m.pt", "world": "cr",
                                                       "deck": [26000000 + k for k in range(8)]}), "utf-8")
        with mock.patch.object(L, "run_world", lambda *_: a._cfg["world"]):
            h = a.history()
        self.assertEqual((h["wins"], h["losses"], h["draws"]), (1, 1, 1))        # the 4th was stopped: not a draw
        self.assertEqual(h["cmp"], [["m.pt", 1, 1, 1]])
        self.assertEqual([m[1:] for m in h["modes"]], [[1, 1, 1]])
        self.assertEqual([(d["w"], d["l"], d["d"]) for d in h["decks"]], [(1, 1, 1)])


class PlaysTextTest(unittest.TestCase):
    def test_abilities_are_not_lost_cards(self):
        self.assertEqual(L.plays_text({"plays": 35, "confirmed_plays": 33, "failed_plays": 0}), "33/33")
        self.assertEqual(L.plays_text({"plays": 34, "confirmed_plays": 33, "failed_plays": 1}), "33/34")
        self.assertEqual(L.plays_text({"plays": 12, "confirmed_plays": 10}), "10/12")     # an old result


class OverlayTest(unittest.TestCase):
    def test_it_draws_on_the_mumu_in_use(self):
        import board_overlay as O
        windows = {11: (100, (0, 0, 900, 2000)), 22: (200, (900, 0, 450, 1000))}      # window -> process, place
        user32 = SimpleNamespace(IsWindowVisible=lambda h: True, IsIconic=lambda h: False,
                                 EnumWindows=lambda cb, _: cb(1, 0), EnumChildWindows=lambda _h, cb, _: [cb(h, 0) for h in windows])
        with mock.patch.multiple(O, user32=user32, _ENUM=lambda f: f, _class=lambda h: "nemuwin", _pid=lambda h: windows[h][0],
                                 _rect=lambda h: windows[h][1]):
            with mock.patch.object(O, "used_vm", return_value={200}):
                self.assertEqual(O.find_game_view(), (900, 0, 450, 1000))       # not the biggest one
            with mock.patch.object(O, "used_vm", return_value=set()):
                self.assertEqual(O.find_game_view(), (0, 0, 900, 2000))         # not known: as before
            del windows[11]
            with mock.patch.object(O, "used_vm", side_effect=AssertionError("one window: nothing to look up")):
                self.assertEqual(O.find_game_view(), (900, 0, 450, 1000))


class UpdateTest(Base):
    def test_every_window_is_closed_the_main_one_last(self):
        a, closed = self.app(), []
        a._window = SimpleNamespace(destroy=lambda: closed.append("main"))
        other = SimpleNamespace(destroy=lambda: closed.append("royaleapi"))
        broken = SimpleNamespace(destroy=mock.Mock(side_effect=RuntimeError))
        a._upd, a._upd_asset, a._upd_lock = {"state": "available", "version": "9.0.0"}, {"size": 1}, threading.Lock()
        a._save_prefs, a._rapi_loaded = lambda **_k: True, threading.Event()
        with mock.patch.dict(sys.modules, {"webview": SimpleNamespace(windows=[a._window, broken, other])}), \
                mock.patch.object(A, "FROZEN", True), mock.patch.object(UP, "download", return_value=Path("s.exe")), \
                mock.patch.object(UP, "install"), mock.patch.object(A.time, "sleep"):
            a.install_update()
            for _ in range(500):
                if "main" in closed:
                    break
                threading.Event().wait(0.01)
        self.assertEqual((closed, a._rapi_loaded.is_set()), (["royaleapi", "main"], True))

    def test_a_failed_automatic_update_is_offered_again(self):
        for tried, running, asks, installs in (("9.0.0", False, True, 0), (None, False, False, 1), (None, True, True, 0)):
            a = self.app(auto_update=True)
            a._upd, a._upd_asset, a._prefs = {"state": "available", "version": "9.0.0"}, {"size": 1}, {"update_tried": tried}
            a._starting = running
            a.check_update, a.install_update = mock.Mock(), mock.Mock(return_value={"ok": True})
            with mock.patch.object(A.time, "sleep"):
                a._update_at_start()
            self.assertEqual((bool(a._upd.get("ask")), a.install_update.call_count), (asks, installs))

    def test_the_notes_begin_with_the_changes(self):
        body = ("**Install:** download `LightAI-Setup-1.6.2.exe` below and run it. Windows may say *unknown publisher*.\n\n"
                "You have v1.5.4 or older? Use the Setup too.\n\n`LightAI-Update-...exe` is for the automatic updates.\n\n"
                "- Fixed: Buttercup could not be loaded when installed with the Setup.\n"
                "- LightAI-Setup-1.6.3.exe is smaller\n\n## How to install\nRun it.\n\n## Also\n- [Link](https://x) and `code`")
        self.assertEqual(UP.plain_notes(body).split("\n"),
                         ["- Fixed: Buttercup could not be loaded when installed with the Setup.",
                          "- LightAI-Setup-1.6.3.exe is smaller", "Also", "- Link and code"])
        self.assertLessEqual(len(UP.plain_notes("- word " * 5000)), 4001)


class PageTest(Base):
    def test_nothing_is_loaded_from_another_site(self):
        self.assertEqual(re.findall(r'(?:href|src)="https?://[^"]*|@import|url\(https?:', HTML), [])

    def test_a_copied_deck_keeps_its_evo_and_hero_cards(self):
        a = self.app()
        ids = [26000000, 26000001, 26000002, 26000003, 26000004, 26000005, 26000006, 26000007]
        url = A._parse_deck_link("copyDeck?deck=" + ";".join(map(str, ids)))["url"]
        a._rapi_decks = {"decks": [{"url": url, "cards": [{"form": f} for f in (1, 2, 0, 0, 0, 0, 0, 0)]}]}
        with mock.patch.object(L, "adb_connected", return_value=True), \
                mock.patch.object(A.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
            self.assertTrue(a.copy_deck(url)["ok"])
            a._rapi_decks, a._last_copy = {"decks": []}, (None, 0.0)
            a.copy_deck(url)                                          # copied again from the list
        cards = a.copied_decks()[0]["cards"]
        self.assertEqual([c["form"] for c in cards], [1, 2, 0, 0, 0, 0, 0, 0])
        self.assertTrue(cards[0]["name"].startswith("Evo ") and cards[1]["name"].startswith("Hero "))


if __name__ == "__main__":
    unittest.main()
