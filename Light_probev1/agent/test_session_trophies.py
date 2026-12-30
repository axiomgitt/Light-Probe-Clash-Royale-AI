"""Trophies of the session (shown on the phone): the game's count at the start of each battle, and what it changed."""
import json
import unittest

import light_app as A
import session_rules as SR


def road(mine, enemy, won, **more):
    return {"terminated": True, "battle_mode": "Trophy Road", "trophies_start": mine, "trophies_enemy": enemy, "won": won, **more}


class CountTest(unittest.TestCase):
    def setUp(self):
        self.t = SR.SessionTrophies(9000)

    def shown(self):
        d = self.t.as_dict()
        return d["start"], d["now"], d["net"], d["battles"]

    def test_before_the_first_battle_the_last_count_is_shown(self):
        self.assertEqual(self.shown(), (None, 9000, 0, []))

    def test_it_goes_up_and_down(self):
        self.t.battle(8000)
        self.assertEqual(self.shown(), (8000, 8000, 0, []))
        self.t.result(road(8000, 8000, True))
        self.assertEqual(self.shown(), (8000, 8030, 30, [30]))
        self.t.battle(8030)
        self.t.result(road(8030, 8030, False))
        self.t.result(road(8000, 8060, False))
        self.assertEqual(self.shown(), (8000, 7975, -25, [30, -30, -25]))

    def test_the_next_battle_puts_the_count_right(self):
        self.t.result(road(8000, 8000, False))
        self.t.battle(7990)
        self.assertEqual(self.shown(), (8000, 7990, -10, [-10]))
        for _ in range(3):
            self.t.battle(7990)               # said at every decision
        self.assertEqual(self.shown(), (8000, 7990, -10, [-10]))

    def test_the_side_found_late_puts_the_start_right(self):
        self.t.battle(5000)                   # the opponent's
        self.t.battle(8000)
        self.t.result(road(8000, 5000, True))
        self.assertEqual(self.shown(), (8000, 8030, 30, [30]))

    def test_battles_that_do_not_count(self):
        self.t.result(road(10293, 12558, True, battle_mode="Challenge"))
        self.t.result(road(10293, 8000, False, battle_mode="Friendly Battle"))
        self.t.result(road(10293, 10293, None))
        self.assertEqual(self.shown(), (10293, 10293, 0, [0, 0, 0]))

    def test_gate(self):
        self.t.result(road(10010, 10010, False))
        self.assertEqual(self.shown(), (10010, 10000, -10, [-10]))

    def test_interrupted_battle(self):
        self.t.interrupted()                  # before any count
        self.t.battle(8000)
        self.t.interrupted()
        self.assertEqual(self.shown(), (8000, 8000, 0, [None]))
        self.t.battle(7970)                   # it was lost
        self.assertEqual(self.shown(), (8000, 7970, -30, [-30]))

    def test_no_count_from_the_game(self):
        for bad in (None, True, -1, "9", 10 ** 9):
            self.t.battle(bad)
        self.t.result({"terminated": True, "won": True})
        self.assertEqual(self.shown(), (None, 9000, 0, [None]))
        self.t.battle(8000)
        self.assertEqual(self.shown(), (8000, 8000, 0, [None]))


class AppTest(unittest.TestCase):
    def test_lines_of_the_bridge(self):
        app = A.Api()
        app._cfg.update(world="cr", sound=False, stop3=False)
        app._tag_new_runs = lambda: None
        app._reset_counters()
        app._handle_line("AI_VIZ = " + json.dumps({"act_prob": 0.1, "elixir": 5, "trophies": 8000}))
        self.assertEqual(app.poll()["trophies"]["start"], 8000)
        app._handle_line(json.dumps(road(8000, 8000, True)))
        self.assertEqual(app.poll()["trophies"], {"start": 8000, "now": 8030, "net": 30, "battles": [30]})
        app._reset_counters()                 # PLAY again: a new session, from what the player has now
        self.assertEqual(app.poll()["trophies"], {"start": None, "now": 8030, "net": 0, "battles": []})
        app._cfg["world"] = "nr"
        self.assertIsNone(app.poll()["trophies"])


if __name__ == "__main__":
    unittest.main()
