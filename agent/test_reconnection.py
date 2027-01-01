"""An Internet cut: the game's window is found in every language, tapped, and the AI goes on. No MuMu, no Internet."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import light_bridge as B
import ui_probe

TEXTS = json.loads((Path(ui_probe.TEXTS_FILE)).read_text("utf-8"))


def window(*texts, button):
    lines = [f'<node text="{t}" resource-id="android:id/message" bounds="[100,900][800,1000]" />' for t in texts]
    return "<hierarchy>" + "".join(lines) + f'<node text="{button}" bounds="[300,1100][600,1200]" /></hierarchy>'


def probe(xml):
    up = ui_probe.UiProbe("adb", "serial")
    up._sh = mock.Mock(return_value=xml)
    return up


class WindowTest(unittest.TestCase):
    def test_every_language_as_written_and_in_capitals(self):
        for text in TEXTS["login"] + TEXTS["reload"]:
            for button in (text, text.upper()):
                with self.subTest(button=button):
                    self.assertEqual(probe(window("Connection lost", button=button)).connection_window(),
                                     ("lost", (450, 1150)))
        self.assertIn("Reconnexion", TEXTS["login"])
        self.assertIn("Try again", TEXTS["login"])

    def test_the_account_used_elsewhere_is_not_taken_back(self):
        for text in TEXTS["other_device"]:
            up = probe(window(text.replace("'", "&apos;"), button="Reload"))
            self.assertEqual(up.connection_window()[0], "other_device")
            self.assertIsNone(up.find_retry_login_button())

    def test_maintenance_is_said(self):
        self.assertEqual(probe(window("Maintenance break", button="Try again")).connection_window()[0], "maintenance")

    def test_nothing_else_is_tapped(self):
        for button in ("Update", "Mettre à jour", "Okay", "Contact Support", ""):
            self.assertIsNone(probe(window("Update is available!", button=button)).connection_window())
        self.assertIsNone(probe("").connection_window())
        self.assertIsNone(probe(window("Account unlock unavailable", button="Try again")).connection_window())

    def test_the_list_is_read_through_a_file(self):          # /dev/tty gives nothing without a terminal
        up = probe("")
        up.connection_window()
        command = up._sh.call_args[0][0]
        self.assertNotIn("/dev/tty", command)
        self.assertIn("cat " + up.UI_DUMP, command)


def automator(windows=(), kinds=(), battles=()):
    touch = mock.Mock(dry_run=False, adb="adb", serial="s", _adb_failures=0, ADB_MAX_FAILURES=3)
    geometry = mock.Mock(width=900, height=2000, ui={})
    auto = B.MatchAutomator(touch, geometry, probe=mock.Mock())
    windows, kinds, battles = list(windows), list(kinds), list(battles)
    last = lambda values, end: (lambda *_a: values.pop(0) if len(values) > 1 else (values[0] if values else end))
    auto._ui_probe = mock.Mock(connection_window=mock.Mock(side_effect=last(windows, None)))
    auto._screen_kind = mock.Mock(side_effect=last(kinds, "?"))
    auto._in_battle = mock.Mock(side_effect=last(battles, False))
    auto._look = mock.Mock(return_value=None)
    return auto


class Clock:
    """time.sleep moves this clock instead of waiting."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        self.now += 0.01
        return self.now

    def sleep(self, seconds):
        self.now += seconds


LOST = ("lost", (450, 1150))


class WaitTest(unittest.TestCase):
    def wait(self, auto):
        clock = Clock()
        with mock.patch.object(B.time, "monotonic", clock.monotonic), mock.patch.object(B.time, "sleep", clock.sleep):
            back = auto.wait_game_back()
        return back, clock.now - 1000.0

    def test_a_short_cut_goes_back_into_the_battle(self):
        auto = automator([LOST, None], battles=[False, False, True])
        back, took = self.wait(auto)
        self.assertEqual(back, "battle")
        auto.touch.raw_tap.assert_called_once_with(450, 1150)
        self.assertLess(took, 5.0)                             # tapped at once, not after 12 s

    def test_a_long_cut_is_waited_for(self):
        auto = automator([LOST] * 30 + [None], battles=[False] * 220 + [True])
        back, took = self.wait(auto)
        self.assertEqual(back, "battle")
        self.assertGreater(took, 90.0)

    def test_it_ends_after_half_an_hour(self):
        auto = automator([LOST])
        back, took = self.wait(auto)
        self.assertEqual(back, "")
        self.assertAlmostEqual(took, 1800.0, delta=60.0)
        self.assertLess(auto.touch.raw_tap.call_count, 100)

    def test_the_battle_was_over_when_the_connection_came_back(self):
        auto = automator([LOST, None], kinds=["?", "?", "combat"])
        self.assertEqual(self.wait(auto)[0], "home")

    def test_the_home_page_without_a_cut_is_left_alone(self):
        auto = automator([None], kinds=["combat"])
        self.assertEqual(self.wait(auto)[0], "")
        auto.touch.raw_tap.assert_not_called()

    def test_another_device_ends_the_wait_without_a_tap(self):
        auto = automator([("other_device", (450, 1150))])
        back, took = self.wait(auto)
        self.assertEqual(back, "")
        self.assertLess(took, 110.0)
        auto.touch.raw_tap.assert_not_called()


class ModeTest(unittest.TestCase):
    def test_only_a_ladder_battle_goes_on_from_the_home_page(self):
        for mode, goes_on in (("Ladder", True), ("Ranked1v1", True), ("Challenge_AllCards", False), ("Friendly", False),
                              ("TeamVsTeam", False), (None, True)):
            with self.subTest(mode=mode):
                auto = automator(kinds=["combat"])
                auto.battle_seen({}, {"gameMode": mode})
                auto.quick_rematch = mock.Mock(return_value=True)
                auto.reconnections += 1
                self.assertEqual(auto.start_next_match(last_won=None), goes_on)
                self.assertEqual(auto.quick_rematch.called, goes_on)
                self.assertEqual(bool(auto.stop_reason), not goes_on)

    def test_without_a_cut_a_challenge_goes_on(self):
        auto = automator(kinds=["combat"])
        auto.battle_seen({}, {"gameMode": "Challenge_AllCards"})
        auto.quick_rematch = mock.Mock(return_value=True)
        self.assertTrue(auto.start_next_match(last_won=None))


class BattleTest(unittest.TestCase):
    def test_a_stopped_clock_looks_for_the_window(self):
        clock = Clock()
        with mock.patch.object(B.time, "monotonic", clock.monotonic):
            watch = B.ReadWatch()
            watch.on_cut = mock.Mock()
            for tick in range(100, 200):
                clock.sleep(0.05)
                watch.seen(tick)
                watch.check()
            watch.on_cut.assert_not_called()                   # nothing is added to a battle that goes on
            for _ in range(250):
                clock.sleep(0.1)
                watch.check()
            self.assertEqual(watch.on_cut.call_count, 5)       # 6, 11, 16, 21, 26 s

    def test_the_reader_is_never_held(self):
        auto = automator()
        free = threading.Event()
        auto._ui_probe.connection_window = mock.Mock(side_effect=lambda: (free.wait(5), LOST)[1])
        started = time.monotonic()
        for _ in range(3):
            auto.reconnect_soon()
        self.assertLess(time.monotonic() - started, 0.5)
        free.set()
        for _ in range(100):
            if auto.reconnections:
                break
            time.sleep(0.02)
        time.sleep(0.1)
        auto.touch.raw_tap.assert_called_once_with(450, 1150)


class SeriesTest(unittest.TestCase):
    def test_a_battle_cut_many_times_does_not_end_the_series(self):
        made = []

        def lost(*_a, **_k):
            made.append(1)
            if len(made) <= 6:
                raise B.ReadLost("lost")
            return {"terminated": True, "won": True, "next_started": True}
        auto = mock.Mock(stop_reason="", reconnections=0)
        auto._in_battle.return_value = True

        def back():
            auto.reconnections += 1
            return "battle"
        auto.wait_game_back.side_effect = back
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(B, "Probe", return_value=mock.Mock(instance_index=0)), \
                mock.patch.object(B, "Gate") as gate, mock.patch.object(B, "_load_model"), mock.patch.object(B, "Touch"), \
                mock.patch.object(B, "detect_resolution", return_value=None), mock.patch.object(B, "_tee_stdout"), \
                mock.patch.object(B, "MatchAutomator", return_value=auto), \
                mock.patch.dict("os.environ", {"LIGHT_ROOTLESS": "0"}), \
                mock.patch.object(B, "run_single_match", side_effect=lost):
            gate.return_value.verify_start.return_value = {"attestation": {}}
            args = B.parse_args(["--loop-matches", "2", "--auto-ui", "--artifact-dir", tmp])
            args.artifact_dir = Path(tmp)
            result = B.run(args)
        self.assertEqual(len(made), 8)                         # 6 cuts, then the two matches asked
        self.assertEqual(len(result["matches"]), 2)


if __name__ == "__main__":
    unittest.main()
