"""Tests for agent/live_view.py (compact window figures)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import live_view as V

COSTS = {26000000: 3.0, 26000001: 3.0, 26000010: 1.0, 26000021: 4.0, 28000000: 4.0, 26000055: 7.0}
ORDER = [26000000, 26000001, 26000010, 26000021, 28000000]


def frame(tick, commands=(), objects=()):
    return {"tick": tick, "commands": list(commands), "objects": list(objects)}


def play(card, tap, number, side=1):
    return {"kind": "play", "owner": side, "tapTick": tap, "cardId": card, "commandCardId": card, "playNumber": number}


class LiveViewTest(unittest.TestCase):
    def view(self, elixir=5.0):
        v = V.EnemyView(1, COSTS, lambda ms: 28000)
        v.start(100, elixir)
        return v

    def test_card_is_hidden_until_it_lands(self):
        v = self.view()
        v.update(frame(105, [play(26000000, 104, 1)]))
        self.assertEqual(v.snapshot()["seen"], 0)
        v.update(frame(124))
        s = v.snapshot()
        self.assertEqual((s["seen"], s["next"][0]["card"], s["hand"]), (1, "Knight", []))
        self.assertAlmostEqual(v.elixir, 5.0 - 3.0 + 24 * 50 * 10 / 28000, places=6)

    def test_back_in_hand_after_four_other_cards(self):
        v = self.view(10.0)
        for i, card in enumerate(ORDER):
            v.update(frame(200 + 100 * i, [play(card, 199 + 100 * i, i + 1)]))
            v.update(frame(220 + 100 * i))
        s = v.snapshot()
        self.assertEqual([c["card"] for c in s["hand"]], ["Knight"])
        self.assertEqual([c["card"] for c in s["next"]], ["Archers", "Skeletons", "Hog Rider", "Fireball"])

    def test_a_refused_card_does_not_shift_the_cycle(self):
        v = self.view(10.0)
        for i, card in enumerate(ORDER):
            if i == 2:
                continue                      # the game refused this card: its number is skipped, nothing was played
            v.update(frame(200 + 100 * i, [play(card, 199 + 100 * i, i + 1)]))
            v.update(frame(220 + 100 * i))
        s = v.snapshot()
        self.assertEqual(s["hand"], [])       # only three cards were played after the Knight
        self.assertEqual(v.after[ORDER[0]], 3)

    def test_a_play_is_counted_once(self):
        v = self.view()
        unit = {"owner": 1, "kind": "troop", "cardId": 26000000, "nativeObjectId": 5000010,
                "secondaryIndex": 0, "landTick": 124}
        v.update(frame(105, [play(26000000, 104, 1)]))
        v.update(frame(124, objects=[unit]))
        v.update(frame(125, objects=[unit]))
        self.assertEqual((v.snapshot()["seen"], v.after[26000000]), (1, 0))

    def test_hero_whose_number_shifted_is_counted_once(self):
        v = self.view()
        hero = {"owner": 1, "kind": "troop", "cardId": 203000000, "nativeObjectId": 5000011,
                "secondaryIndex": 11, "landTick": 124}
        v.update(frame(105, [play(26000000, 104, 13)]))
        v.update(frame(126, objects=[hero]))
        v.update(frame(127, objects=[hero]))
        self.assertAlmostEqual(v.elixir, 5.0 - 3.0 + 27 * 50 * 10 / 28000, places=6)

    def test_own_evolution_counted_from_plays(self):
        from types import SimpleNamespace as N
        specs = {27000000: N(elixir_cost=3, evolution=N(cycle_required=2)), 26000010: N(elixir_cost=1, evolution=None)}
        v, seen = V.LiveView(1, specs, lambda ms: 28000), []
        deck = [{"cardId": 27000000, "cardParameter": 0x30c02801}, {"cardId": 26000010, "cardParameter": 0x10402800}]
        for i, param in enumerate((0x30c82880, 0x30c82900, 0x30c82981, 0x30c82880)):      # read in a real match
            raw = dict(frame(100 * i + 5, [dict(play(27000000, 100 * i + 1, i + 1), cardParameter=param)]),
                       players=[{"owner": 1, "deck": deck}])
            v.update(raw)
            v.update(raw)
            seen.append(v.snapshot(raw, N(players=()), 1)["evo"])
        self.assertEqual([e[0]["done"] for e in seen], [1, 2, 0, 1])
        self.assertEqual((len(seen[0]), seen[0][0]["card"], seen[0][0]["need"]), (1, "Cannon", 2))

    def test_towers_as_the_player_sees_them(self):
        from types import SimpleNamespace as N
        tower = lambda side, kind, x, hp: {"owner": side, "kind": "tower-" + kind, "x": x, "hp": hp, "maxHp": 2000}
        objs = [tower(0, "king", 9000, 2000), tower(0, "princess", 3500, 500), tower(1, "king", 9000, 1000),
                tower(1, "princess", 14500, 2000)]                     # enemy's left princess (x 3500) is down
        self.assertEqual(V.LiveView(0, {}, lambda ms: 28000).towers(frame(1, objects=objs)),
                         {"me": [0.25, 1.0, 0.0], "foe": [0.0, 0.5, 1.0]})
        # the top player sees the arena turned: x 14500 is on their left
        self.assertEqual(V.LiveView(1, {}, lambda ms: 28000).towers(frame(1, objects=objs)),
                         {"me": [1.0, 0.5, 0.0], "foe": [0.0, 1.0, 0.25]})

    def test_feed_has_both_sides_newest_first(self):
        from types import SimpleNamespace as N
        specs = {c: N(elixir_cost=k, evolution=None) for c, k in COSTS.items()}
        v = V.LiveView(0, specs, lambda ms: 28000)
        v.enemy.start(100, 5.0)
        v.update(frame(100))
        v.update(frame(105, [play(26000000, 104, 1, side=1), play(28000000, 110, 1, side=0)]))
        v.update(frame(124))
        v.update(frame(130))
        feed = v.feed()
        self.assertEqual([(f["card"], f["me"], f["cost"]) for f in feed], [("Fireball", True, 4), ("Knight", False, 3)])
        self.assertEqual(feed[0]["at"], "2:54")

    def test_own_cards_are_ignored(self):
        v = self.view()
        v.update(frame(105, [play(26000000, 104, 1, side=0)]))
        v.update(frame(130))
        self.assertEqual(v.snapshot()["seen"], 0)

    def test_evolved_and_hero_ids(self):
        self.assertEqual(V.base_card(13000000, COSTS), 26000000)
        self.assertEqual(V.base_card(203000021, COSTS), 26000021)
        self.assertIsNone(V.base_card(99, COSTS))

    def test_clock(self):
        self.assertEqual(V.clock(0), (180, False))
        self.assertEqual(V.clock(3599), (1, False))
        self.assertEqual(V.clock(3600), (120, True))
        self.assertEqual(V.clock(9000), (0, True))

    def test_names(self):
        self.assertEqual(V.pretty("IceSpirits"), "Ice Spirit")
        self.assertEqual(V.pretty("HogRider"), "Hog Rider")

    def test_only_the_hero_itself_has_an_ability(self):
        costs = {**COSTS, 26000069: 4.0, 26000023: 3.0}
        king = {"nativeObjectId": 5000050, "owner": 1, "kind": "troop", "name": "SkeletonKing", "cardId": 26000069, "hp": 9, "maxHp": 9}
        ice = {**king, "nativeObjectId": 5000051, "name": "IceWizardHero", "cardId": 203000023}
        own = [king, ice, {**king, "nativeObjectId": 5000052, "name": "SkeletonKingSkeleton"},
               {**king, "nativeObjectId": 5000053, "kind": "projectile", "name": "SkeletonKingProjectile"}]
        timer = {"owner": 1, "remainingCharges": 1, "remainingCooldownMs": 0}
        v = V.EnemyView(1, costs, lambda _ms: 28000)
        v.start(0, 8.0)
        v.update({"tick": 100, "objects": own, "abilityTimers": [{**timer, "objectIds": [5000050]}, {**timer, "objectIds": [5000051]}]})
        self.assertEqual({a["id"]: a["cost"] for a in v.ability_states()}, {5000050: 2, 5000051: 2})
        w = V.EnemyView(1, costs, lambda _ms: 28000)      # a reader without the game's timers: the names tell
        w.start(0, 8.0)
        w.update({"tick": 100, "objects": own})
        self.assertEqual([a["id"] for a in w.ability_states()], [5000050])

    def test_enemy_hero_ability_cooldown_and_elixir_cost(self):
        costs = dict(COSTS)
        costs[26000072] = 5.0  # Archer Queen
        v = V.EnemyView(1, costs, lambda _ms: 28000)
        v.start(0, 8.0)
        # Archer Queen appears on board (ready, not casting yet)
        v.update({"tick": 100, "objects": [
            {"nativeObjectId": 5000050, "owner": 1, "kind": "troop", "name": "ArcherQueen",
             "cardId": 26000072, "hp": 1000, "maxHp": 1000, "stateRaw": 1, "tags": 0}
        ]})
        s1 = v.snapshot()
        self.assertEqual(len(s1["abilities"]), 1)
        self.assertTrue(s1["abilities"][0]["ready"])
        elx_before = s1["elixir"]
        # Archer Queen activates ability (stateRaw=10)
        v.update({"tick": 120, "objects": [
            {"nativeObjectId": 5000050, "owner": 1, "kind": "troop", "name": "ArcherQueen",
             "cardId": 26000072, "hp": 1000, "maxHp": 1000, "stateRaw": 10, "tags": 0}
        ]})
        s2 = v.snapshot()
        self.assertFalse(s2["abilities"][0]["ready"])
        self.assertGreater(s2["abilities"][0]["cooldown_s"], 15.0)
        # Elixir should have dropped by ~1 (ability cost) minus regen over 20 ticks (~0.36)
        self.assertLess(s2["elixir"], elx_before)
        # After 17s (340 ticks), ability is ready again
        v.update({"tick": 460, "objects": [
            {"nativeObjectId": 5000050, "owner": 1, "kind": "troop", "name": "ArcherQueen",
             "cardId": 26000072, "hp": 1000, "maxHp": 1000, "stateRaw": 1, "tags": 0}
        ]})
        s3 = v.snapshot()
        self.assertTrue(s3["abilities"][0]["ready"])
        self.assertEqual(s3["abilities"][0]["cooldown_s"], 0.0)


if __name__ == "__main__":
    unittest.main()
