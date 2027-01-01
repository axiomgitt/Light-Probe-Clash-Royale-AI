"""Tests unitaires pour les modules ajoutes a Light AI."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))


class TestLightAddons(unittest.TestCase):
    def test_fast_freeze(self) -> None:
        import fast_freeze
        self.assertTrue(fast_freeze.install())
        import native_runner.contracts as contracts
        frozen = contracts._freeze({"a": [1, 2, {"b": True}], "c": None})
        self.assertEqual(frozen["a"][2]["b"], True)

    def test_spell_flight(self) -> None:
        import spell_flight
        # Fireball vers une tour adverse (~23 cases) : ~38 ticks (~1.9 s)
        ft = spell_flight.flight_ticks(28000000, 0, (3, 25))
        self.assertGreater(ft, 25)
        self.assertLess(ft, 50)
        # Zap : instantane (0 tick)
        self.assertEqual(spell_flight.flight_ticks(28000008, 0, (3, 25)), 0)
        self.assertEqual(spell_flight.expected_impact_tick(28000008, 0, (3, 25), 500), 500)

    def test_cycle_intel(self) -> None:
        import cycle_intel
        tag = cycle_intel.tag_from_account(12, 345678)
        self.assertTrue(tag.startswith("#"))
        self.assertEqual(cycle_intel.account_from_tag(tag), (12, 345678))

        deck = [26000000 + i for i in range(8)]
        tracker = cycle_intel.CycleTracker(deck)
        self.assertEqual(len(tracker.states), 40320)
        rem = tracker.observe(deck[0])
        self.assertLess(rem, 40320)
        for cid in deck[1:5]:
            tracker.observe(cid)
        hand, _certain = tracker.hand_probabilities()
        self.assertEqual(len(hand), 4)
        nxt, prob, _ = tracker.next_card_probability()
        self.assertIn(nxt, deck)
        self.assertGreater(prob, 0.0)

    def test_two_v_two_normalization(self) -> None:
        import two_v_two
        frame = {
            "player_count": 4,
            "players": [
                {"owner": 0, "elixir": 6.0},
                {"owner": 1, "elixir": 4.0},
                {"owner": 2, "elixir": 5.0},
                {"owner": 3, "elixir": 8.0},
            ],
            "objects": [
                {"owner": 0, "kind": "tower-king", "cardId": 5000000, "x": 8000, "y": 3000, "hp": 3000},
                {"owner": 2, "kind": "tower-king", "cardId": 5000000, "x": 10000, "y": 3000, "hp": 2500},
                {"owner": 1, "kind": "tower-king", "cardId": 5000000, "x": 8000, "y": 29000, "hp": 4000},
                {"owner": 3, "kind": "tower-king", "cardId": 5000000, "x": 10000, "y": 29000, "hp": 4000},
                {"owner": 3, "kind": "troop", "cardId": 26000000, "x": 9000, "y": 16000, "hp": 500},
            ],
        }
        self.assertTrue(two_v_two.is_two_v_two(frame))
        norm = two_v_two.normalize_frame_to_1v1(frame, local_seat=0)
        self.assertEqual(norm["player_count"], 2)
        self.assertEqual(len(norm["players"]), 2)
        self.assertEqual(norm["players"][1]["elixir"], 8.0)
        kings = [o for o in norm["objects"] if o["kind"] == "tower-king"]
        self.assertEqual(len(kings), 2)
        king0 = next(k for k in kings if k["owner"] == 0)
        self.assertEqual(king0["hp"], 2500)

    def test_build_profiles(self) -> None:
        import build_profiles
        p13 = build_profiles.get_profile(160635013, "x86_64")
        p17 = build_profiles.get_profile(172612006, "x86_64")
        self.assertIsNotNone(p13)
        self.assertIsNotNone(p17)
        self.assertEqual(p13["manager_rva"], 29624736)
        self.assertEqual(p17["manager_rva"], 31333496)
        self.assertEqual(len(p17["vtables"]), 5)

    def test_turn_clock_math(self) -> None:
        import turn_clock
        self.assertEqual(turn_clock.certain_land(100) % 10, 2)
        tc = turn_clock.TurnClock("adb", "serial", autostart=False)
        tc.record_arrival(1_000_000, 109)
        status, at_us = tc.touch_at(122, now_us=1_100_000)
        self.assertEqual(status, "tap")
        self.assertEqual(at_us, 1_000_000 + turn_clock.AIM_MS * 1000 - turn_clock.TOUCH_TO_UP_US)

    def test_ui_probe_retry_login_parse(self) -> None:
        import ui_probe
        up = ui_probe.UiProbe("adb", "serial")
        up._sh = lambda cmd, timeout=8.0: '<node text="RETRY LOGIN" bounds="[300,1100][600,1200]" />'
        self.assertEqual(up.find_retry_login_button(), (450, 1150))

    def test_live_view_decoded_units(self) -> None:
        import live_view
        objs = live_view.decoded_units({"objects": [{"stateRaw": 6, "tags": (1 << 3)}]})
        self.assertEqual(objs[0]["stateName"], "underground")
        self.assertEqual(len(objs[0]["tagNames"]), 1)

    def test_lightai_placement_guard(self) -> None:
        import placement_guard
        # Arc-X ennemi en col 3 (x=3500, y=19500), Inferno voulue en (1, 12) -> d=7280 gu (near-miss)
        raw = {"objects": [{"owner": 1, "hp": 1500, "name": "Xbow", "cardId": 27000008, "x": 3500, "y": 19500}]}
        nc, nr, note = placement_guard.guard_placement(27000003, 1, 12, owner=0, raw=raw)
        self.assertIsNotNone(note)
        self.assertNotEqual((nc, nr), (1, 12))
        # Hors near-miss : aucune modification
        free = {(c, r) for c in range(18) for r in range(12)}         # only where the game takes the card, never the river
        for owner, side in ((0, range(14)), (1, range(18, 32))):
            for bx in range(500, 18000, 1000):
                bow = {"objects": [{**raw["objects"][0], "owner": 1 - owner, "x": bx, "y": 19500 if owner == 0 else 12500}]}
                for c in range(18):
                    for r in side:
                        self.assertIn(placement_guard.guard_placement(27000003, c, r, owner=owner, raw=bow)[1], side)
                        x, y, moved = placement_guard.guard_placement(27000003, c, r, owner=owner, raw=bow, is_legal=lambda *t: t in free)
                        self.assertTrue(moved is None or (x, y) in free)
        nc2, nr2, note2 = placement_guard.guard_placement(26000000, 1, 12, owner=0, raw=raw)
        self.assertIsNone(note2)
        self.assertEqual((nc2, nr2), (1, 12))

    def test_lightai_tower_spells(self) -> None:
        import tower_spells
        # Arrows niveau 11 = 75 degats tour
        self.assertEqual(tower_spells.crown_damage(28000001, 11), 75)
        chk = tower_spells.check_tower_finish(28000001, 11, owner=0, col=3, row=25, enemy_towers={"left": 60, "right": 2000})
        self.assertIsNotNone(chk)
        self.assertEqual(chk.tower, "left")
        self.assertTrue(chk.target_hits)

    def test_lightai_drag_preview(self) -> None:
        import drag_preview
        dp = drag_preview.DragPreview(min_confirmations=3, cooldown_ticks=10)
        self.assertIsNone(dp.on_wait(100, 2, 26000000))
        self.assertIsNone(dp.on_wait(105, 2, 26000000))
        self.assertEqual(dp.on_wait(110, 2, 26000000), 2)
        self.assertTrue(dp.on_play(115, 2, 26000000))
        self.assertIsNone(dp.on_wait(120, 2, 26000000))  # en cooldown

    def test_lightai_lucky_chest_and_barrel_import(self) -> None:
        import barrel_landing
        import lucky_chest
        import numpy as np
        # Fond violet uni -> detecte 'purple_backdrop'
        img = np.zeros((200, 100, 4), dtype=np.uint8)
        img[:, :, 0] = 120  # R
        img[:, :, 1] = 40   # G
        img[:, :, 2] = 180  # B (> R+10, R > G+20)
        img[:, :, 3] = 255
        self.assertEqual(lucky_chest.detect_lucky_chest(100, 200, img.tobytes()), "purple_backdrop")
        self.assertTrue(hasattr(barrel_landing, "BarrelLandingTracker") or len(dir(barrel_landing)) > 5)


if __name__ == "__main__":
    unittest.main()
