"""Tests: a battle that can no longer be read ends, STOP works while starting, the probe status is honest."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import light_app as A
import light_bridge as B
import light_launcher as L


class ReadWatchTest(unittest.TestCase):
    def test_another_deck_in_the_same_battle_is_the_next_round_of_a_duel(self):
        one, two = list(range(26000001, 26000009)), list(range(26000011, 26000019))
        w = B.ReadWatch()
        for tick, deck in ((100, one), (105, one[::-1]), (110, two), (115, one), (120, []), (125, two), (130, two)):
            w.seen(tick, deck)
            w.check()                                  # same cards, one odd read or no deck: the match goes on
        w.seen(135, two)
        with self.assertRaises(B.NextRound):
            w.check()
        w = B.ReadWatch()
        for tick in (3600, 3700):
            w.seen(tick, one, 0)
            w.check()
        w.seen(6, two, 3980)                           # the clock of a new round starts again: not a lost battle
        with self.assertRaises(B.NextRound):
            w.check()

    def test_failed_reads_end_the_match(self):
        w = B.ReadWatch(0.05)
        w.seen(100)
        w.failed(B.BridgeError("no battle manager"))
        w.check()                                     # a short cut is tolerated
        time.sleep(0.08)
        with self.assertRaisesRegex(B.ReadLost, "no battle manager"):
            w.check()

    def test_frozen_clock_ends_the_match(self):
        w = B.ReadWatch(0.05)
        w.seen(100)
        time.sleep(0.08)
        w.seen(100)
        with self.assertRaisesRegex(B.ReadLost, "frozen"):
            w.check()

    def test_a_moving_clock_goes_on(self):
        w = B.ReadWatch(0.4)                          # a busy PC can be late by a tenth of a second
        for tick in range(100, 106):
            w.seen(tick)
            time.sleep(0.1)
            w.check()

    def test_another_battle_ends_the_match(self):
        w = B.ReadWatch()
        w.seen(3000)
        w.seen(2995)                                  # a late frame is not another battle
        w.check()
        w.seen(20)
        with self.assertRaisesRegex(B.ReadLost, "another one"):
            w.check()


class SeriesTest(unittest.TestCase):
    def series(self, back, error=None):
        """3 matches asked, every one loses its reading. Returns (matches tried, next-match taps, error)."""
        auto = mock.Mock(stop_reason="", reconnections=0)
        auto._in_battle.return_value = False
        auto._screen_kind.return_value = back or "?"
        auto.wait_game_back.return_value = back
        auto.start_next_match.return_value = True
        auto.wait_new_battle.return_value = True
        probe = mock.Mock(instance_index=0)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(B, "Probe", return_value=probe), \
                mock.patch.object(B, "Gate") as gate, mock.patch.object(B, "_load_model"), \
                mock.patch.object(B, "Touch"), mock.patch.object(B, "detect_resolution", return_value=None), \
                mock.patch.object(B, "MatchAutomator", return_value=auto), mock.patch.object(B, "_tee_stdout"), \
                mock.patch.dict("os.environ", {"LIGHT_ROOTLESS": "0"}), \
                mock.patch.object(B, "run_single_match", side_effect=error or B.ReadLost("lost")) as match:
            gate.return_value.verify_start.return_value = {"attestation": {}}
            args = B.parse_args(["--loop-matches", "3", "--auto-ui", "--artifact-dir", tmp])
            args.artifact_dir = Path(tmp)
            error = None
            try:
                B.run(args)
            except Exception as err:
                error = err
        return match.call_count, auto.start_next_match.call_count, error

    def test_game_closed_stops_without_tapping(self):
        tried, taps, error = self.series("")
        self.assertEqual((tried, taps), (1, 0))
        self.assertIsInstance(error, B.ReadLost)

    def test_end_screen_goes_on(self):
        tried, taps, _ = self.series("result")
        self.assertEqual((tried, taps), (3, 3))      # one tap at the start, two between matches

    def test_new_battle_goes_on_without_tapping(self):
        tried, taps, _ = self.series("battle")
        self.assertEqual((tried, taps), (3, 0))

    def test_stop_after_an_interrupted_match(self):
        with mock.patch.dict(B._FINISH, {"asked": True}):
            tried, taps, error = self.series("result")
        self.assertEqual((tried, taps, error), (1, 1, None))     # the tap at the start, none for a new battle

    def test_the_rounds_of_a_duel_are_one_match(self):
        ok = {"terminated": True, "won": True}
        tried, taps, error = self.series("", [B.NextRound("r2"), B.NextRound("r3"), ok, ok, ok])
        self.assertEqual((tried, taps, error), (5, 2, None))      # three rounds, then two matches; no tap between rounds

    def test_a_bug_in_one_match_does_not_end_the_series(self):
        ok = {"terminated": True, "won": True}
        tried, _, error = self.series("result", [ValueError("bad frame"), ok, ok])
        self.assertEqual((tried, error), (3, None))

    def test_wrong_side_is_played_again_on_the_other(self):
        ok = {"terminated": True, "won": True}
        tried, _, error = self.series("", [B.SideSwitch(1), ok, ok, ok])
        self.assertEqual((tried, error), (4, None))


def app(**cfg):
    a = object.__new__(API)
    a._cfg = {**A.DEFAULT_CFG, "rootless": False, **cfg}
    a._lock, a._logs, a._log_id = threading.Lock(), [], 0
    a._ai_proc, a._starting, a._cancel_start = None, False, False
    a._busy_probe = a._prepare_now = False
    a._upd = {"state": "none"}
    a._session_no = a._run_games = 0
    a._neural, a._status_seq = {}, 0
    a._selected = {"path": Path(__file__), "problem": "", "name": "m.pt", "bridge": "b", "mb": 1.0}
    a._session_dirs = lambda: set()
    a._tag_new_runs = lambda: None
    a._python_ready = lambda: True
    a._adb_serial_var = SimpleNamespace(get=lambda: "s")
    a._probe_port_var = SimpleNamespace(get=lambda: 26789)
    a._game_target_var = SimpleNamespace(get=lambda: L.GAME_CR)
    a._verify_attest_var = SimpleNamespace(get=lambda: a._cfg["attest"])
    a._prepare_on_start_var = SimpleNamespace(get=lambda: a._cfg["prep"])
    return a


API = next(c for c in vars(A).values() if isinstance(c, type) and "start_ai" in vars(c))


class AppTest(unittest.TestCase):
    def test_stop_while_starting(self):
        a, go = app(), threading.Event()
        a._ensure_probe_ready = lambda: go.wait(5)
        with mock.patch.object(A.subprocess, "Popen") as popen:
            self.assertTrue(a.start_ai()["ok"])
            a.toggle_ai()                             # STOP during the preparation
            go.set()
            for _ in range(100):
                if not a._running():
                    break
                time.sleep(0.02)
        popen.assert_not_called()
        self.assertFalse(a._running())
        self.assertIn("Stopped before the AI started.", [x["m"] for x in a._logs])

    def ready(self, info, attest=False, prep=False):
        a = app(attest=attest, prep=prep)
        with mock.patch.object(L, "adb_connected", return_value=True), mock.patch.object(L.subprocess, "run"), \
                mock.patch.object(L, "_reader_older_than_game", return_value=False), \
                mock.patch.object(L, "_reader_outdated", return_value=False), \
                mock.patch.object(L, "probe_attest_ok", return_value=info):
            return a._ensure_probe_ready(), " ".join(x["m"] for x in a._logs)

    def test_probe_status_is_honest(self):
        ok, text = self.ready((False, "offline"))
        self.assertFalse(ok)                          # nothing answers: never "attested"
        self.assertNotIn("Probe attested", text)
        ok, text = self.ready((False, "unattested"))
        self.assertTrue(ok)                           # the player turned the check off
        self.assertIn("NOT attested", text)
        ok, text = self.ready((True, "abc"), attest=True)
        self.assertTrue(ok)
        self.assertIn("Probe attested", text)


if __name__ == "__main__":
    unittest.main()
