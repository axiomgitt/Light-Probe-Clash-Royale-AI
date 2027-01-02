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

    def test_a_sentence_inside_a_longer_text_still_counts(self):
        text = TEXTS["other_device"][0]
        if len(ui_probe._plain(text)) >= 12:
            up = probe(window("Oops! " + text.replace("'", "&apos;") + " (code 7)", button="Reload"))
            self.assertEqual(up.connection_window()[0], "other_device")

    def test_a_retry_button_of_android_is_not_the_game_s(self):
        node = '<node text="Retry" package="{}" bounds="[300,1100][600,1200]" />'
        for package, found in (("com.supercell.clashroyale", True), ("nullsroyale.rel.free", True), ("com.android.vending", False),
                               ("android", False), ("com.google.android.gms", False), ("com.mumu.launcher", False)):
            up = probe("<hierarchy>" + node.format(package) + "</hierarchy>")
            self.assertEqual(up.connection_window() is not None, found, package)

    def test_short_sentences_without_latin_letters_count_inside_a_text_too(self):
        short = [t for kind in ("unlock", "maintenance") for t in TEXTS[kind]
                 if 5 <= len(ui_probe._plain(t)) < 12 and not any("a" <= c <= "z" for c in ui_probe._plain(t))]
        self.assertTrue(short)
        for text in short:
            kind = "unlock" if text in TEXTS["unlock"] else "maintenance"
            found = probe(window("（" + text + "）123", button="Try again")).connection_window()
            self.assertEqual(found is None if kind == "unlock" else found[0] == "maintenance", True, text)

    def test_adb_is_not_connected_again_at_every_look(self):
        up = ui_probe.UiProbe("adb", "127.0.0.1:16384", connect=True)
        up._sh = mock.Mock(return_value="")
        with mock.patch.object(ui_probe.subprocess, "run") as run:
            for _ in range(5):
                up.connection_window()
        self.assertEqual(run.call_count, 1)                    # ADB is off in MuMu: once a minute is enough
        slow = ui_probe.UiProbe("adb", "127.0.0.1:16384", connect=True)
        clock = Clock()
        slow._sh = mock.Mock(side_effect=lambda *_a, **_k: (clock.sleep(8.0), "")[1])
        with mock.patch.object(ui_probe.subprocess, "run") as run, mock.patch.object(ui_probe.time, "monotonic", clock.monotonic):
            slow.connection_window()
        run.assert_not_called()                                # a busy emulator: connecting would not help

    def test_a_screen_that_could_not_be_read_is_not_an_empty_screen(self):
        up = probe("")
        self.assertIsNone(up.connection_window())
        self.assertTrue(up.dump_failed)
        up = probe('<hierarchy rotation="0"><node text="" bounds="[0,0][900,1600]" /></hierarchy>')
        self.assertIsNone(up.connection_window())
        self.assertFalse(up.dump_failed)

    def test_rootless_connects_adb_itself(self):
        up = ui_probe.UiProbe("adb", "127.0.0.1:16384", connect=True)
        up._sh = mock.Mock(side_effect=["", window("Connection lost", button="Try again")])
        with mock.patch.object(ui_probe.subprocess, "run") as run:
            self.assertEqual(up.connection_window(), ("lost", (450, 1150)))
        self.assertEqual(run.call_args[0][0], ["adb", "connect", "127.0.0.1:16384"])
        self.assertFalse(up.dump_failed)
        plain = probe("")                                      # with root the probe keeps ADB connected: no extra command
        with mock.patch.object(ui_probe.subprocess, "run") as run:
            plain.connection_window()
        run.assert_not_called()

    def test_the_screen_size_follows_the_way_it_is_turned(self):
        up = probe('<hierarchy rotation="1"></hierarchy>')
        up.connection_window()
        up._sh = mock.Mock(return_value="Physical size: 1080x1920\nOverride size: 900x1600\n")
        self.assertEqual(up.screen_size(), (1600, 900))
        up._turned = False
        self.assertEqual(up.screen_size(), (900, 1600))
        up._sh.assert_called_once()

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

    def test_the_button_was_tapped_while_the_clock_was_stopped(self):
        """The look made during the battle taps first; the home page that follows is the end of that battle."""
        auto = automator([None], kinds=["?", "combat"])
        auto.reconnections = 1
        back, took = self.wait(auto)
        self.assertEqual(back, "home")
        self.assertLess(took, 30.0)

    def test_an_unknown_screen_after_the_tap_goes_to_the_menus(self):
        auto = automator([LOST, None], kinds=["?"])
        back, took = self.wait(auto)
        self.assertEqual(back, "home")
        self.assertGreater(took, 85.0)

    def test_a_screen_that_adb_cannot_read_keeps_the_wait_going(self):
        auto = automator([LOST] + [None] * 4 + [LOST, None], battles=[False] * 80 + [True])
        auto._ui_probe.dump_failed = True
        back, took = self.wait(auto)
        self.assertEqual(back, "battle")
        self.assertGreater(took, 95.0)

    def test_an_emulator_that_was_closed_is_not_waited_for_half_an_hour(self):
        auto = automator([LOST, None])
        auto._ui_probe.dump_failed = True
        back, took = self.wait(auto)
        self.assertEqual(back, "")
        self.assertLess(took, 200.0)

    def test_no_tap_on_unknown_screens_after_the_wait(self):
        auto = automator([LOST, None], kinds=["?"])
        auto._unknown_left = 8                                  # given by the end screen of the battle before
        self.assertEqual(self.wait(auto)[0], "home")
        self.assertEqual(auto._unknown_left, 0)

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


    def test_the_battle_button_is_never_tapped_after_a_cut_in_a_challenge(self):
        """Whatever path leads to it: a window closed on the home page, a page that came late."""
        for mode, tapped in (("Challenge_AllCards", False), ("Ladder", True)):
            auto = automator(kinds=["combat"])
            auto.battle_seen({}, {"gameMode": mode})
            auto._settled = mock.Mock(return_value=True)
            auto._gem_counter = mock.Mock(return_value=None)
            auto._costs = mock.Mock(return_value=False)
            auto.reconnections += 1
            self.assertEqual(auto._tap_battle(450, 1622), tapped)
            self.assertEqual(auto.touch.raw_tap.called, tapped)
            self.assertEqual(bool(auto.stop_reason), not tapped)

    def test_a_battle_that_went_on_after_the_cut_keeps_its_mode(self):
        auto = automator(kinds=["combat"])
        auto.battle_seen({}, {"gameMode": "Challenge_AllCards"})
        auto.quick_rematch = mock.Mock(return_value=True)
        auto.reconnections += 1                 # the button was tapped during the battle...
        auto.battle_back()                      # ...and its clock moved again: the game never left the challenge
        self.assertTrue(auto.start_next_match(last_won=True, known_end=True))
        self.assertFalse(auto.stop_reason)


class RootlessTest(unittest.TestCase):
    """In Rootless mode the touches do not use ADB: up to 1.6.4 the window was never looked for."""

    def auto(self, size=None):
        touch = mock.Mock(dry_run=False, adb="", serial="mumu-ipc:0")
        auto = B.MatchAutomator(touch, mock.Mock(width=900, height=2000, ui={}), probe=mock.Mock(),
                                adb=("adb.exe", "127.0.0.1:16384"))
        auto._look = mock.Mock(return_value=None)
        self.made = mock.Mock(connection_window=mock.Mock(return_value=LOST), dump_failed=False,
                              screen_size=mock.Mock(return_value=size))
        return auto

    def test_the_window_is_read_through_adb_and_tapped_through_mumu(self):
        auto = self.auto()
        with mock.patch.object(ui_probe, "UiProbe", return_value=self.made) as made:
            self.assertEqual(auto._reconnect(), "lost")
            auto._reconnect()
        made.assert_called_once_with("adb.exe", "127.0.0.1:16384", connect=True)
        self.assertEqual(auto.touch.raw_tap.call_args_list, [mock.call(450, 1150)] * 2)
        self.assertEqual(auto.reconnections, 2)

    def test_the_button_is_tapped_where_it_is_on_another_screen_size(self):
        auto = self.auto(size=(450, 1000))
        with mock.patch.object(ui_probe, "UiProbe", return_value=self.made):
            auto._reconnect()
        auto.touch.raw_tap.assert_called_once_with(900, 2300)

    def test_without_adb_it_is_said_once(self):
        auto = self.auto()
        self.made.connection_window.return_value, self.made.dump_failed = None, True
        with mock.patch.object(ui_probe, "UiProbe", return_value=self.made), mock.patch("builtins.print") as said:
            self.assertEqual([auto._reconnect() for _ in range(3)], [""] * 3)
        self.assertEqual(sum("ADB" in str(c) for c in said.call_args_list), 1)
        auto.touch.raw_tap.assert_not_called()

    def test_nothing_without_adb_and_in_a_dry_run(self):
        touch = mock.Mock(dry_run=True, adb="")
        auto = B.MatchAutomator(touch, mock.Mock(width=900, height=2000, ui={}), adb=("adb.exe", "s"))
        self.assertEqual(auto._reconnect(), "")
        auto = B.MatchAutomator(mock.Mock(dry_run=False, adb=""), mock.Mock(width=900, height=2000, ui={}))
        self.assertEqual(auto._reconnect(), "")


class WaitingForABattleTest(unittest.TestCase):
    def test_the_window_is_looked_for_while_no_battle_is_read(self):
        """First search of a session, or a second cut just after the first: nothing looked for an hour."""
        clock, looks = Clock(), []
        probe_, gate = mock.Mock(), mock.Mock()
        probe_.observe.return_value = {"players": [], "ended": False}
        with mock.patch.object(B.time, "monotonic", clock.monotonic), mock.patch.object(B.time, "sleep", clock.sleep):
            with self.assertRaises(B.BridgeError):
                B.wait_for_battle(probe_, gate, timeout=100.0, idle=lambda: looks.append(clock.now))
            with self.assertRaises(B.BridgeError):
                B.wait_for_battle(probe_, gate, timeout=100.0)
        self.assertIn(len(looks), (4, 5))

    def look(self, mode, matches=5, auto_ui=True):
        auto = automator()
        auto.reconnect_soon = mock.Mock()
        if mode:
            auto.battle_seen({}, {"gameMode": mode})
        args = mock.Mock(auto_ui=auto_ui, loop_matches=matches)
        return auto, args, B.battle_wait_look(auto, args)

    def test_the_look_is_made_on_another_thread_and_obeys_the_switch(self):
        auto, args, look = self.look("Ladder")
        look()
        auto.reconnect_soon.assert_called_once()               # never the look itself: it can take many seconds
        args.auto_ui = False                                   # auto-play switched off during the wait
        look()
        auto.reconnect_soon.assert_called_once()

    def test_after_the_tap_a_ladder_series_goes_on_from_the_menus(self):
        auto, _args, look = self.look("Ladder")
        auto.reconnections += 1
        with self.assertRaises(B.ReadLost):
            look()

    def test_after_the_tap_the_mode_must_be_known(self):
        """First battle of a session, a challenge, one match asked: the home page's Battle button is not tapped."""
        for mode, matches in ((None, 5), ("Challenge_AllCards", 5), ("Ladder", 1)):
            auto, _args, look = self.look(mode, matches)
            auto.reconnections += 1
            with mock.patch("builtins.print") as said:
                look()
                look()
            self.assertEqual(said.call_count, 1, mode)
            self.assertEqual(auto.reconnect_soon.call_count, 2)


class BattleTest(unittest.TestCase):
    def test_the_clock_moving_again_is_told(self):
        clock = Clock()
        with mock.patch.object(B.time, "monotonic", clock.monotonic):
            watch = B.ReadWatch()
            watch.on_cut, watch.on_back = mock.Mock(), mock.Mock()
            watch.seen(100)
            watch.seen(101)
            watch.on_back.assert_not_called()                  # a battle that was never cut
            clock.sleep(8.0)
            watch.check()
            watch.on_cut.assert_called_once()
            watch.seen(101)
            watch.on_back.assert_not_called()                  # still stopped
            watch.seen(102)
            watch.seen(103)
            watch.on_back.assert_called_once()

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
