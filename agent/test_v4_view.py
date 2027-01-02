"""Tests: what a V4 model sees (v4_view.py), Null's rows, tower ids, deck forms, opponent search."""
from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import light_bridge as B
import v4_view as V
from native_runner.training.v4.factory import build_episode_tensorizer_v4, production_semantic_bundle

DECK = (26000001, 26000000, 28000000, 28000008, 26000014, 26000021, 27000000, 26000010)


def tower(owner, kind, x, y, oid, hp=3000):
    return {"nativeObjectId": oid, "owner": owner, "kind": kind, "cardId": -1, "objectIndex": -1, "dataGlobalId":
            35000000 + (kind != "tower-king"), "x": x, "y": y, "hp": hp, "maxHp": 3000}


TOWERS = [tower(0, "tower-king", 9000, 3000, 1), tower(0, "tower-princess", 3500, 6500, 2),
          tower(0, "tower-princess", 14500, 6500, 3), tower(1, "tower-king", 9000, 29000, 4),
          tower(1, "tower-princess", 3500, 25500, 5), tower(1, "tower-princess", 14500, 25500, 6)]


def frame(tick, objects=(), commands=(), crowns=(0, 0), towers=TOWERS):
    hand = [{"handIndex": i, "deckSlot": i, "cardId": c, "cost": 3, "cardParameter": 0} for i, c in enumerate(DECK[:4])]
    return {"ok": True, "tick": tick, "ended": False, "winner": None, "crownsRaw": list(crowns),
            "players": [{"owner": 0, "elixir": 7.0, "hand": hand, "nextCard": {"cardId": DECK[4], "deckSlot": 4},
                         "deck": [{"deckSlot": i, "cardId": c, "cost": 3, "cardParameter": 0} for i, c in enumerate(DECK)],
                         "cycle": [{"cardId": c} for c in DECK[4:]]},
                        {"owner": 1, "elixir": 7.0, "hand": [], "nextCard": None, "deck": [], "cycle": []}],
            "objects": list(towers) + list(objects), "commands": list(commands)}


def tap(owner, tick, card, n=1, deck_card=0, param=0):
    return {"kind": "play", "owner": owner, "tapTick": tick, "cardId": card, "deckCardId": deck_card, "playNumber": n,
            "cardParameter": param, "x": 9000, "y": 20000}


class V4ViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = production_semantic_bundle()

    def view(self, **kw):
        return V.V4View(0, self.bundle.card_specs, DECK, **kw)

    def obs(self, raw):
        return B.build_observation(raw, 0, self.bundle, B.RULESET_ID)

    def test_elixir_speed(self):
        self.assertEqual([V.elixir_multiplier(t) for t in (0, 2399, 2400, 4799, 4800)], [1, 1, 2, 2, 3])
        self.assertEqual(self.view().apply(self.obs(frame(3000))).time.elixir_multiplier, 2.0)

    def test_an_enemy_card_is_known_only_once_it_lands(self):
        v = self.view()
        v.update(frame(100, commands=[tap(1, 95, 26000003)]))
        self.assertEqual(v.revealed[1], set())
        v.update(frame(115))                              # the game has dropped the touch from its list
        self.assertEqual(v.revealed[1], set())
        v.update(frame(116))
        self.assertEqual(v.revealed[1], {26000003})

    def test_the_model_follows_the_enemy_elixir(self):
        v = self.view()
        t = build_episode_tensorizer_v4(SimpleNamespace(deck0=DECK, deck1=(), tags={}), actor_owner=0)
        t.reject_unknown_public_semantics = False
        first = frame(100)
        v.update(first)
        t.start_episode(v.apply(self.obs(first)), initial_elixir={0: 7.0, 1: v.enemy_start_elixir(100, 7.0)})
        t.tensorize(v.apply(self.obs(first)))
        self.assertAlmostEqual(t.tracker.elixir_interval(1)[1], 7.0, places=3)
        for tick in (105, 110, 126, 131):                 # a Giant (5 elixir) touched at tick 104
            raw = frame(tick, commands=[tap(1, 104, 26000003)] if tick < 125 else [])
            v.update(raw)
            t.tensorize(v.apply(self.obs(raw)))
        self.assertAlmostEqual(t.tracker.elixir_interval(1)[1], 7.0 + 31 / 56 - 5, delta=0.1)
        self.assertEqual(t.tracker.revealed_cards(1), (26000003,))      # counted once, although shown several times

    def test_without_taps_the_board_is_read_and_a_bursting_barrel_is_not_a_play(self):
        v = self.view()
        v.update(frame(100))
        unit = {"owner": 1, "kind": "troop", "x": 9000, "y": 20000, "hp": 100, "maxHp": 100}
        with mock.patch.object(v.board, "add"):
            for tick, card in ((120, 26000056), (180, 26000056), (240, 26000003), (300, 26000000), (360, 26000001),
                               (420, 26000056)):
                v.board.plays.append({"owner": 1, "cardId": card, "landTick": tick, "x": 9000, "y": 20000})
                v.update(frame(tick, [dict(unit, cardId=card, nativeObjectId=tick)]))
        self.assertEqual(v._order[1], [26000056, 26000003, 26000000, 26000001, 26000056])

    def test_a_ninth_card_is_a_misread(self):
        v = self.view()
        cards = [c for c in sorted(self.bundle.card_specs) if 26000000 <= c < 26000012]
        for n, c in enumerate(cards):
            v.update(frame(200 + 30 * n, commands=[tap(1, 170 + 30 * n, c, n)]))
        self.assertEqual(len(v.revealed[1]), 8)           # the model refuses more, and would stop deciding

    def test_mirror(self):
        v = self.view()
        v.update(frame(200, commands=[tap(1, 170, 26000003, 1), tap(1, 175, 26000003, 2, deck_card=28000006)]))
        ev = v.apply(self.obs(frame(200))).events[-1]
        self.assertEqual((ev.card_id, ev.data["effective_card_id"], ev.data["effective_cost"]), (28000006, 26000003, 6.0))
        w = self.view()
        w.update(frame(200, commands=[tap(1, 170, 26000003, 1, deck_card=28000006)]))     # copies an unseen card
        self.assertEqual(w.revealed[1], set())
        x = self.view()                                   # as the readers give an enemy Mirror: without the copied card
        x.update(frame(200, commands=[tap(1, 170, 26000003, 1), tap(1, 175, 28000006, 2, deck_card=0)]))
        ev = x.apply(self.obs(frame(200))).events[-1]
        self.assertEqual((ev.card_id, ev.data["effective_card_id"], ev.data["effective_cost"]), (28000006, 26000003, 6.0))
        y = self.view()
        y.update(frame(200, commands=[tap(1, 170, 28000006, 1, deck_card=0)]))            # copies nothing known
        self.assertEqual(y.revealed[1], set())

    def test_a_destroyed_tower_stays_in_the_list(self):
        v = self.view()
        self.assertEqual(sum(t.active for t in v.apply(self.obs(frame(100))).towers), 6)
        left = [t for t in TOWERS if t["nativeObjectId"] != 5]
        seen = v.apply(self.obs(frame(200, crowns=(1, 0), towers=left))).towers
        self.assertEqual([(t.entity_id, t.hitpoints, t.max_hitpoints) for t in seen if not t.active], [(5, 0.0, 3000.0)])
        self.assertEqual(len(v.apply(self.obs(frame(200, towers=left))).towers), 5)      # no crown: only a missed read


class NullsTest(unittest.TestCase):
    def landed(self, n, dy, owner=1):
        t = B.PendingActionTracker()
        t.landed = [{"card": 26000000, "cell": [5, 15], "dx": 0.0, "dy": dy if owner == 1 else -dy} for _ in range(n)]
        return t

    def test_rows_follow_the_landings(self):
        with tempfile.TemporaryDirectory() as tmp:
            for owner in (0, 1):
                touch = SimpleNamespace(geometry=B.Geometry(row_shift=0.0))
                state = {"from": 0, "changes": 0}
                B._check_row_shift(touch, self.landed(5, 1.0, owner), owner, state, Path(tmp))
                self.assertEqual(touch.geometry.row_shift, 0.0)              # not enough proof yet
                B._check_row_shift(touch, self.landed(6, 1.0, owner), owner, state, Path(tmp))
                self.assertEqual(touch.geometry.row_shift, -1.0)             # one tile too low: aim one row higher
            touch = SimpleNamespace(geometry=B.Geometry(row_shift=-1.0))
            B._check_row_shift(touch, self.landed(10, 0.1), 1, {"from": 0, "changes": 0}, Path(tmp))
            self.assertEqual(touch.geometry.row_shift, -1.0)                 # they land right: nothing moves

    def test_a_landing_is_measured(self):
        t = B.PendingActionTracker()
        t.register(owner=0, hand_slot=0, card_id=DECK[0], cost=3, col=5, row=10, tick=100, pre_elixir=7.0,
                   pre_object_ids=frozenset())
        raw = frame(121, [{"nativeObjectId": 50, "owner": 0, "kind": "troop", "cardId": DECK[0], "x": 5500, "y": 9500}])
        raw["players"][0]["hand"][0]["cardId"] = DECK[4]
        t.reconcile(raw)
        self.assertEqual((t.landed[0]["dx"], t.landed[0]["dy"]), (0.0, -1.0))

    def test_shift_and_offset_move_the_tap(self):
        g = B.Geometry()
        up = dataclasses.replace(g, row_shift=-1.0)
        self.assertAlmostEqual(g.arena_point(8, 17, 1)[1] - up.arena_point(8, 17, 1)[1], (1490 - 226) / 32, delta=1)
        a, right = g.arena_point(8, 17, 1), g.arena_point(8, 17, 1, (0.5, 0.0))
        self.assertGreater(right[0], a[0])
        self.assertLess(g.arena_point(8, 17, 0, (0.5, 0.0))[0], g.arena_point(8, 17, 0)[0])    # board turned round

    def test_towers_with_another_id(self):
        odd = {"cardId": -1, "objectIndex": -1, "dataGlobalId": 1471932914, "x": 9000, "y": 29000, "maxHp": 4800, "hp": 4800}
        self.assertTrue(B._is_real_tower(odd))
        self.assertFalse(B._is_real_tower({**odd, "maxHp": 600}))          # a spawned unit
        self.assertFalse(B._is_real_tower({**odd, "x": 5000, "y": 15000}))

    def test_deck_forms(self):
        self.assertEqual([B._deck_slot_form({"cardId": 26000000, "cardParameter": p}) for p in
                          (0x10402800, 0x10402801, 0x10482880, 0x40902802, 0x40902800)], [0, 1, 1, 2, 2])


class SearchTest(unittest.TestCase):
    def test_a_long_search_is_waited_out(self):
        auto = B.MatchAutomator(mock.Mock(dry_run=True), B.Geometry(), probe=mock.Mock())
        with mock.patch.object(auto, "_screen_kind", return_value="searching"), \
                mock.patch.object(auto, "wait_new_battle", side_effect=[False, False, True]) as wait:
            self.assertTrue(auto.wait_search())
            self.assertEqual(wait.call_count, 3)
        with mock.patch.object(auto, "_screen_kind", return_value="searching"), mock.patch.object(auto, "_tap") as t, \
                mock.patch.object(auto, "_in_battle", return_value=False):
            self.assertTrue(auto.quick_rematch())
            t.assert_not_called()                          # never on Cancel

    def screen(self, boxes):
        w, h = 90, 200
        px = bytearray(w * h * 4)
        for (x0, y0, x1, y1), rgb in boxes:
            for y in range(int(y0 * h) - 2, int(y1 * h) + 3):
                for x in range(int(x0 * w) - 2, int(x1 * w) + 3):
                    if 0 <= x < w and 0 <= y < h:
                        px[(y * w + x) * 4:(y * w + x) * 4 + 3] = bytes(rgb)
        return w, h, bytes(px)

    def test_screens(self):
        A = B.MatchAutomator
        auto = A(mock.Mock(dry_run=True), B.Geometry(), probe=mock.Mock())
        blue, red, yellow = (90, 170, 250), (230, 60, 60), (255, 190, 40)
        for boxes, kind in (([(A.CANCEL_BOX, red)], "searching"), ([(A.TROPHY_OK_BOX, blue)], "trophy_ok"),
                            ([(A.COMBAT_BOX, yellow), (A.TROPHY_OK_BOX, blue)], "combat"), ([(A.OK_BOX, blue)], "ok")):
            with mock.patch.object(auto, "_screen", return_value=self.screen(boxes)):
                self.assertEqual(auto._screen_kind(), kind)


if __name__ == "__main__":
    unittest.main()
