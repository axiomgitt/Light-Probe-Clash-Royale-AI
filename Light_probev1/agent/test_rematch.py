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
COMBAT = screen(((340, 1580, 560, 1670), YELLOW))


class RematchTest(unittest.TestCase):
    def setUp(self):
        self.now, self.taps, self.battle, self.reward = 0.0, [], False, None
        touch = mock.Mock(adb="", dry_run=True)
        touch.raw_tap.side_effect = self.on_tap
        geometry = B.Geometry.from_profile(B.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        self.auto = B.MatchAutomator(touch, geometry, probe=mock.Mock())
        self.auto._in_battle = lambda: self.battle
        self.auto._screen = lambda: self.show()
        self.on_play_again = lambda: None
        self.on_ok = lambda: None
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
        self.assertEqual(len(self.taps), 3)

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

    def test_after_a_friendly_battle_battle_is_never_tapped(self):
        self.auto.friendly = True
        self.show = lambda: COMBAT
        self.assertEqual(self.auto._screen_kind(), "combat")
        self.assertTrue(self.auto.start_next_match(last_won=None))
        self.assertEqual(self.taps, [])
        self.assertTrue(self.auto.friendly)

    def test_three_losses_still_stop(self):
        self.show = lambda: FRIENDLY
        self.auto.consecutive_losses = 2
        self.assertFalse(self.auto.start_next_match(last_won=False, known_end=True))
        self.assertEqual(self.taps, [])


if __name__ == "__main__":
    unittest.main()
