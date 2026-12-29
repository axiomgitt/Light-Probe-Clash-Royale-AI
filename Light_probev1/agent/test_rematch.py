"""Tests: the fast verified rematch for all battle modes (friendly, ranked/trophy, classic/challenges)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import light_bridge as B

W, H = 900, 2000
RIBBON, TROPHIES = (38, 99, 177), (19, 68, 131)
YELLOW, BLUE = (255, 188, 40), (77, 175, 255)


def screen(*areas):
    px = bytearray(bytes((20, 20, 20, 255)) * (W * H))
    for (x0, y0, x1, y1), color in areas:
        row = bytes((*color, 255)) * (x1 - x0)
        for y in range(y0, y1):
            px[(y * W + x0) * 4:(y * W + x1) * 4] = row
    return W, H, bytes(px)


BUTTONS = (((190, 1600, 430, 1710), YELLOW), ((470, 1600, 710, 1710), BLUE))
OUR_RIBBON = ((125, 1080, 780, 1200), RIBBON)
EMPTY = screen()
FRIENDLY = screen(OUR_RIBBON, *BUTTONS)
TROPHY = screen(OUR_RIBBON, ((655, 1122, 765, 1168), TROPHIES), *BUTTONS)
CLASSIC = screen(((360, 1560, 540, 1640), BLUE))
POPUP = screen(((253, 1487, 646, 1598), (22, 140, 255)))   # wide Close button of an event window
COMBAT = screen(((340, 1580, 560, 1670), YELLOW))
HOME = screen(((340, 1580, 560, 1670), YELLOW), ((305, 1850, 595, 2000), (73, 107, 141)))


class RematchTest(unittest.TestCase):
    def setUp(self):
        self.now, self.taps, self.battle, self.reward = 0.0, [], False, None
        touch = mock.Mock(adb="", dry_run=True)
        touch.raw_tap.side_effect = self.on_tap
        geometry = B.Geometry.from_profile(B.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        self.auto = B.MatchAutomator(touch, geometry, probe=mock.Mock())
        self.auto._in_battle = lambda: self.battle
        self.auto._screen = lambda: self.show()
        self.auto._save_unknown = lambda shot, keep=40: ""        # no test picture among the real ones
        self.label = "Combat"                                     # what the yellow button says, away from home
        self.auto._ocr = lambda png: ([{"t": self.label, "x": 300, "y": 500, "w": 90, "h": 30}], 2000)
        self.on_play_again = lambda: None
        self.on_ok = lambda: None
        self.on_close = lambda: None
        self.on_combat = lambda: None
        for patch in (mock.patch.object(B.time, "monotonic", lambda: self.now),
                      mock.patch.object(B.time, "sleep", self.sleep),
                      mock.patch("lucky_chest.detect_lucky_chest", lambda *shot: self.reward)):
            patch.start()
            self.addCleanup(patch.stop)

    def sleep(self, seconds):
        self.now += seconds

    def on_tap(self, x, y):
        self.taps.append((round(self.now, 1), x, y))
        if (x, y) == (310, 1652):
            self.on_play_again()
        elif (x, y) == (450, 1600):
            self.on_ok()
        elif (x, y) == (450, 1570):
            self.on_close()
        elif (x, y) in ((450, 1640), (450, 1622)):
            self.on_combat()
        elif (x, y) == (450, 1100):
            self.reward = None

    def start_battle(self):
        self.battle = True
        self.show = lambda: EMPTY

    def test_taps_as_soon_as_the_button_shows(self):
        self.show = lambda: FRIENDLY if self.now >= 3 and not self.battle else EMPTY
        self.on_play_again = lambda: setattr(self, "battle", True)
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertEqual(len(self.taps), 1)
        self.assertLess(self.taps[0][0], 5.5)
        self.assertTrue(self.auto.friendly)

    def test_a_missed_tap_is_repeated(self):
        self.show = lambda: FRIENDLY
        self.on_play_again = lambda: self.start_battle() if len(self.taps) == 2 else None
        self.assertTrue(self.auto.quick_rematch())
        self.assertEqual(len(self.taps), 2)

    def test_the_friend_has_time_to_accept(self):
        self.show = lambda: FRIENDLY
        self.assertTrue(self.auto.quick_rematch())
        self.assertEqual(len(self.taps), 3)          # never more, whatever the friend does
        self.assertGreaterEqual(self.now, 60)

    def test_a_reward_before_the_buttons_is_closed(self):
        self.reward = "reward"
        self.show = lambda: EMPTY if self.reward or self.battle else FRIENDLY
        self.on_play_again = self.start_battle
        self.assertTrue(self.auto.quick_rematch())
        self.assertEqual([t[1:] for t in self.taps], [(450, 1100), (310, 1652)])

    def test_a_reward_after_the_tap_is_closed(self):
        self.show = lambda: FRIENDLY

        def reward():
            self.reward, self.show = "chest", lambda: EMPTY
        self.on_play_again = reward
        self.assertTrue(self.auto.quick_rematch(accept_s=5))
        self.assertEqual([t[1:] for t in self.taps], [(310, 1652), (450, 1100)])

    def test_ranked_trophy_battle_uses_fast_verified_rematch(self):
        self.show = lambda: TROPHY if self.now >= 2 and not self.battle else EMPTY
        self.on_play_again = lambda: self.start_battle() if len(self.taps) == 2 else None
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertFalse(self.auto.friendly)
        self.assertEqual(len(self.taps), 2)
        self.assertLess(self.taps[0][0], 4.5)
        self.assertEqual([t[1:] for t in self.taps], [(310, 1652), (310, 1652)])

    def test_ranked_battle_closes_reward_before_and_after_play_again(self):
        self.reward = "chest"
        self.show = lambda: EMPTY if self.reward or self.battle else TROPHY

        def after_tap():
            if len(self.taps) == 2:
                self.reward = "reward"
                self.show = lambda: EMPTY if self.reward else COMBAT
        self.on_play_again = after_tap
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.quick_rematch(ranked_wait_s=15))
        self.assertFalse(self.auto.friendly)
        self.assertEqual([t[1:] for t in self.taps], [(450, 1100), (310, 1652), (450, 1100), (450, 1622)])

    def test_ranked_battle_caps_retries_at_three_taps(self):
        self.show = lambda: TROPHY
        self.assertTrue(self.auto.quick_rematch(ranked_wait_s=15))
        self.assertFalse(self.auto.friendly)
        self.assertEqual([t[1:] for t in self.taps], [(310, 1652)] * 3 + [(640, 1652)] * 2)     # then OK, twice at most

    def test_classic_challenge_ok_then_reward_then_combat(self):
        self.show = lambda: CLASSIC

        def after_ok():
            self.reward = "chest"
            self.show = lambda: EMPTY if self.reward else COMBAT
        self.on_ok = after_ok
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertFalse(self.auto.friendly)
        self.assertEqual([t[1:] for t in self.taps], [(450, 1600), (450, 1100), (450, 1622)])

    def test_classic_missed_ok_tap_is_retried(self):
        self.show = lambda: CLASSIC
        self.on_ok = lambda: setattr(self, "show", lambda: COMBAT) if len(self.taps) == 2 else None
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.quick_rematch(ranked_wait_s=15))
        self.assertEqual([t[1:] for t in self.taps], [(450, 1600), (450, 1600), (450, 1622)])

    def test_event_window_over_the_end_screen_is_closed_first(self):
        self.show = lambda: POPUP
        self.assertEqual(self.auto._screen_kind(), "popup")
        self.on_close = lambda: setattr(self, "show", lambda: CLASSIC)
        self.on_ok = lambda: setattr(self, "show", lambda: COMBAT)
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertEqual([t[1:] for t in self.taps], [(450, 1570), (450, 1600), (450, 1622)])

    def test_a_long_chest_is_opened_although_the_reader_is_slow(self):
        def slow():                       # the root reader outside a battle
            self.now += 0 if self.battle else 7.0
            return self.battle
        self.auto._in_battle = slow
        left = [9]

        def tap(x, y):
            self.taps.append((round(self.now, 1), x, y))
            if (x, y) == (450, 1600):
                self.reward, self.show = "reward", lambda: EMPTY
            elif (x, y) == (450, 1100):
                left[0] -= 1
                if not left[0]:
                    self.reward, self.show = None, lambda: COMBAT
            elif (x, y) == (450, 1622):
                self.start_battle()
        self.auto.touch.raw_tap.side_effect = tap
        self.show = lambda: CLASSIC
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertTrue(self.battle)
        self.assertEqual([t[1:] for t in self.taps], [(450, 1600)] + [(450, 1100)] * 9 + [(450, 1622)])

    def classic_end_then(self, screens):
        """OK, then `screens` unknown animations one after the other, each passed by a tap on the left edge, then home."""
        self.show, left = lambda: CLASSIC, [screens]

        def ok():
            self.show = lambda: EMPTY if left[0] > 0 else HOME
        self.on_ok = ok
        self.on_combat = self.start_battle
        tap = self.on_tap
        self.on_bottom = lambda: left.__setitem__(0, left[0] - 1)
        self.auto.touch.raw_tap.side_effect = lambda x, y: (tap(x, y), (x, y) == (7, 1360) and self.on_bottom())
        self.kept = []
        self.auto._save_unknown = lambda shot: self.kept.append(1) or "x.png"

    def test_unknown_animations_after_ok_are_passed(self):
        self.classic_end_then(3)
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertTrue(self.battle)
        self.assertEqual([t[1:] for t in self.taps], [(450, 1600)] + [(7, 1360)] * 3 + [(450, 1622)])
        self.assertEqual(len(self.kept), 3)
        self.assertGreaterEqual(self.taps[1][0] - self.taps[0][0], 4.0)      # a normal change of page is left alone

    def test_unknown_screen_that_stays_gets_eight_taps_at_most(self):
        self.classic_end_then(10 ** 6)
        self.auto.start_next_match(last_won=True, known_end=True)
        for _ in range(3):
            self.auto.start_next_match(last_won=None)
        self.assertEqual([t[1:] for t in self.taps].count((7, 1360)), 8)
        self.assertEqual({t[1:] for t in self.taps}, {(450, 1600), (7, 1360)})

    def test_unknown_screen_is_not_tapped_before_the_end_screen_or_while_loading(self):
        self.classic_end_then(0)
        self.on_combat = lambda: setattr(self, "show", lambda: EMPTY)        # Battle tapped: the battle is loading
        self.auto.quick_rematch()
        self.assertEqual([t[1:] for t in self.taps], [(450, 1600), (450, 1622)])
        self.taps.clear()
        self.auto._unknown_left, self.show = 0, lambda: EMPTY
        self.assertFalse(self.auto.quick_rematch())
        self.auto._ok_then_combat()
        self.assertEqual(self.taps, [])

    def test_unknown_screen_after_a_friendly_battle_is_left_alone(self):
        self.auto.friendly, self.auto._unknown_left, self.show = True, 8, lambda: EMPTY
        self.auto._ok_then_combat()
        self.assertEqual(self.taps, [])

    def test_unknown_picture_is_saved_and_old_ones_dropped(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            self.auto.UNKNOWN_DIR = Path(folder) / "u"
            del self.auto._save_unknown
            names = []
            for left in range(3):
                self.auto._unknown_left = left
                names.append(self.auto._save_unknown(HOME, keep=2))
            self.assertTrue(all(names))
            self.assertEqual(len(list(self.auto.UNKNOWN_DIR.glob("*.png"))), 2)

    def test_a_reward_screen_that_never_ends_is_left(self):
        self.show, self.reward = lambda: EMPTY, "reward"
        self.auto.touch.raw_tap.side_effect = lambda x, y: self.taps.append((x, y))
        self.assertTrue(self.auto._close_reward())
        self.assertEqual(len(self.taps), 15)

    def test_first_battle_starts_from_the_home_page(self):
        self.show = lambda: HOME
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.start_first_match())
        self.assertEqual([t[1:] for t in self.taps], [(450, 1622)])

    def test_first_battle_never_taps_a_yellow_button_elsewhere(self):
        self.show = lambda: COMBAT              # same yellow button, but the Battle page is not the open one
        self.assertFalse(self.auto.start_first_match())
        self.assertEqual(self.taps, [])

    def test_first_battle_leaves_a_battle_or_a_search_alone(self):
        self.battle, self.show = True, lambda: HOME
        self.assertTrue(self.auto.start_first_match())
        self.battle, self.show = False, lambda: screen(((330, 1530, 580, 1665), (230, 60, 60)))
        self.assertTrue(self.auto.start_first_match())
        self.assertEqual(self.taps, [])

    def test_first_battle_from_a_chest_left_open(self):
        self.show, self.reward = lambda: EMPTY if self.reward else HOME, "card"
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.start_first_match())
        self.assertEqual([t[1:] for t in self.taps], [(450, 1100), (450, 1622)])

    def test_event_window_opening_after_the_ok_tap(self):
        self.show = lambda: CLASSIC
        self.on_ok = lambda: setattr(self, "show", lambda: POPUP if len(self.taps) == 1 else COMBAT)
        self.on_close = lambda: setattr(self, "show", lambda: CLASSIC)
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.quick_rematch(ranked_wait_s=15))
        self.assertEqual([t[1:] for t in self.taps], [(450, 1600), (450, 1570), (450, 1600), (450, 1622)])

    def test_after_a_friendly_battle_battle_is_never_tapped(self):
        self.auto.friendly = True
        self.show = lambda: COMBAT
        self.assertEqual(self.auto._screen_kind(), "combat")
        self.assertTrue(self.auto.start_next_match(last_won=None))
        self.assertEqual(self.taps, [])
        self.assertTrue(self.auto.friendly)

    def _dead_play_again(self, then):
        """Play Again never answers; the OK button next to it leads to `then`."""
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.auto.UNKNOWN_DIR = Path(folder.name)
        del self.auto._save_unknown
        self.show = lambda: TROPHY
        tap = self.auto.touch.raw_tap.side_effect

        def on_tap(x, y):
            tap(x, y)
            if y == 1652 and x > 600:
                self.show = lambda: then
        self.auto.touch.raw_tap.side_effect = on_tap

    def test_play_again_without_effect_goes_through_ok_then_battle(self):
        self._dead_play_again(HOME)
        self.on_combat = self.start_battle
        self.assertTrue(self.auto.start_next_match(last_won=True, known_end=True))
        self.assertTrue(self.battle)
        self.assertEqual([t[1:] for t in self.taps], [(310, 1652)] * 3 + [(640, 1652), (450, 1622)])
        self.assertEqual(len(list(self.auto.UNKNOWN_DIR.glob("*.png"))), 1)

    def test_play_again_without_effect_never_enters_a_challenge(self):
        self._dead_play_again(COMBAT)                     # a yellow button, not on the home page and not read as Battle
        self.label = "Entrer"
        self.auto.quick_rematch()
        self.assertIn("could not be read", self.auto.stop_reason)
        self.assertEqual([t[1:] for t in self.taps], [(310, 1652)] * 3 + [(640, 1652)])

    def test_search_that_starts_late_is_not_cancelled(self):
        self._dead_play_again(HOME)
        searching = screen(((330, 1530, 580, 1665), (230, 60, 60)))
        self.show = lambda: TROPHY if self.now < 12 else searching
        self.assertTrue(self.auto.quick_rematch())
        self.assertEqual([t[1:] for t in self.taps], [(310, 1652)] * 3)

    def test_a_friend_end_screen_is_never_left(self):
        self.show = lambda: FRIENDLY
        self.auto.quick_rematch()
        self.assertEqual({t[1:] for t in self.taps}, {(310, 1652)})

    def test_three_losses_still_stop(self):
        self.show = lambda: FRIENDLY
        self.auto.consecutive_losses = 2
        self.assertFalse(self.auto.start_next_match(last_won=False, known_end=True))
        self.assertEqual(self.taps, [])


class MenuFingerTest(unittest.TestCase):
    """A menu is tapped on the touch screen that played the battle (Null's ignored the other one)."""

    def touch(self, human_ready):
        import human_touch
        t = B.Touch.__new__(B.Touch)
        t.dry_run, t._touch_dev = False, ("/dev/input/event4", 900, 2000)
        t.geometry = B.Geometry.from_profile(B.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        t._human = human_touch.HumanFinger(900, 2000)
        t._fast = mock.Mock(human_ready=human_ready)
        t._fast.stroke.side_effect = lambda command: self.sent.append(command) or self.works
        t._adb_shell = lambda *a: self.sent.append(a[0])
        self.sent, self.works = [], True
        return t

    def kinds(self):
        return ["virtual" if c.startswith("stroke ") else "event4" for c in self.sent]

    def test_humanized_battle_then_menu(self):
        t = self.touch(True)
        with mock.patch.object(B.time, "monotonic", side_effect=[100.0, 102.6, 105.2, 130.0]):
            for _ in range(4):
                t.raw_tap(310, 1652)
        self.assertEqual(self.kinds(), ["virtual", "event4", "virtual", "virtual"])
        x, y = map(int, self.sent[0].split()[2:4])
        self.assertTrue(200 < x < 420 and 1610 < y < 1700, (x, y))              # well inside Play Again

    def test_plain_battle_keeps_the_plain_tap(self):
        t = self.touch(False)
        t.raw_tap(310, 1652)
        self.assertEqual(self.kinds(), ["event4"])

    def test_a_lost_virtual_screen_falls_back(self):
        t = self.touch(True)
        self.works = False
        t.raw_tap(310, 1652)
        self.assertEqual(self.kinds(), ["virtual", "event4"])


if __name__ == "__main__":
    unittest.main()
