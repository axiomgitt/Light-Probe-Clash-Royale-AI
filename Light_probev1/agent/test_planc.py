"""Plan C bridge and card forms. The parts that need a model file run only when one is in modele/ (or LIGHT_PLANC_MODEL)."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np  # noqa: E402
import torch  # noqa: E402

import light_bridge as B  # noqa: E402
import light_launcher as L  # noqa: E402
import live_view  # noqa: E402
import model_catalog as MC  # noqa: E402
import name_maps  # noqa: E402
from cr_rl_adapter import CrRlSession  # noqa: E402
from planc_adapter import PlanCSession, is_planc_checkpoint, load_planc  # noqa: E402
from test_light_bridge import _sample_raw  # noqa: E402

MODELS = [Path(p) for p in os.environ.get("LIGHT_PLANC_MODEL", "").split(";") if p] or \
    [p for p in sorted((Path(__file__).resolve().parent.parent / "modele").glob("*.pt")) if "planc" in p.name.lower()]
ODDS = torch.log(torch.tensor([[0.97, 0.006, 0.02, 0.001, 0.003]]))


class Choices(unittest.TestCase):
    def test_plays_at_its_own_rate_and_its_best_card(self):
        s = PlanCSession.__new__(PlanCSession)
        s.act_draws = 0
        torch.manual_seed(1)
        picks = [s._pick_card(ODDS) for _ in range(20000)]
        self.assertAlmostEqual(sum(1 for p in picks if p) / len(picks), 0.03, delta=0.006)
        self.assertEqual({p for p in picks if p}, {2})
        place = torch.full((576,), -1e9)
        place[100], place[101] = 3.0, 2.9
        self.assertEqual({s._pick_cell(place) for _ in range(50)}, {100})

    def test_cr_rl_chooses_as_before(self):
        s = CrRlSession.__new__(CrRlSession)
        s.sample, s.temperature = False, 1.0
        self.assertEqual(s._pick_card(ODDS), 0)
        s.sample = True
        torch.manual_seed(0)
        self.assertGreater(len({s._pick_card(ODDS) for _ in range(3000)}), 2)

    def test_uses_the_games_legal_tiles(self):
        s = PlanCSession.__new__(PlanCSession)
        s.owner, s.game_mask_used = 1, 0
        rows = [[False] * 18 for _ in range(32)]
        rows[31][8] = True
        author = np.ones(576, bool)
        obs = NS(action_mask=NS(placement_masks={"0": {"row_major": rows}}))
        self.assertEqual(list(np.flatnonzero(s._legal_cells(obs, 0, author))), [8])      # view row 0 = row 31
        self.assertIs(s._legal_cells(NS(action_mask=None), 0, author), author)

    def test_both_models_can_be_installed(self):
        found = {e["file"]: e for e in MC.CATALOG if e["bridge_tag"] == "Plan C"}
        self.assertEqual(set(found), {"PlanC-EntityV2-106780410.pt", "Kylmaro-PlanC-u280.pt"})
        self.assertEqual(L.bridge_meta(L.BRIDGE_PLANC)[0], "Plan C")
        self.assertIn("Furnace", L.expected_deck_for_model("Kylmaro-PlanC-u280.pt", L.BRIDGE_PLANC)[0])


@unittest.skipUnless(MODELS, "no Plan C model here")
class WithTheModel(unittest.TestCase):
    def test_recognised_loaded_and_plays(self):
        from native_runner.training.v4.factory import production_semantic_bundle
        bundle = production_semantic_bundle()
        for path in MODELS:
            self.assertEqual(L.detect_checkpoint_bridge(path), L.BRIDGE_PLANC)
            self.assertTrue(is_planc_checkpoint(path))
            loaded = B._load_model(path, "cpu")
            self.assertTrue(loaded.is_planc)
            session, plays, first = PlanCSession(loaded, owner=0), 0, None
            torch.manual_seed(0)
            for tick in range(95, 495, 5):
                raw = _sample_raw(tick, elixir=9.0)
                obs = B.build_observation(raw, 0, bundle, B.RULESET_ID, pending_tracker=B.PendingActionTracker(owner=0),
                                          event_tracker=B.EventTracker(), opponent_tracker=B.OpponentDeckTracker(1))
                if first is None:
                    session.start_episode(obs)
                actions = session.decide(obs).decoded.actions
                first = session.h.clone() if first is None else first
                plays += sum(a.kind.name == "PLAY_CARD" for a in actions)
            self.assertFalse(torch.equal(first, session.h))          # its memory follows the match
            self.assertGreater(plays, 0, path.name)


class CardForms(unittest.TestCase):
    FORMS = {13000098: 27000002, 13000085: 28000008, 13000081: 28000004, 13000075: 26000085, 13000043: 26000043,
             203000088: 27000009, 203000107: 28000015, 203000014: 26000014}

    def test_an_evolved_or_hero_card_is_its_own_card(self):
        for form, card in self.FORMS.items():
            self.assertTrue(B._same_card(form, card), form)
            self.assertEqual(live_view.base_card(form, {card: 3.0, 26000098: 5.0}), card)
        self.assertFalse(B._same_card(13000098, 26000098))           # evolved Mortar, not the Super Knight

    def test_same_table_as_golemsmash(self):
        from golemsmash_adapter import S90_FORM_TO_BASE
        for form, card in S90_FORM_TO_BASE.items():
            same = name_maps.EVOLVED_BUILDINGS.get(form, card if form % 1_000_000 == card % 1_000_000 else None)
            self.assertEqual(same, card, form)

    def test_what_a_unit_leaves_behind_is_not_a_new_card(self):
        """Seen live: the bomb of a Balloon was counted as a second Balloon."""
        for card, thing in (("Balloon", "BalloonBomb"), ("Balloon", "BalloonHero_Bomb"), ("GiantSkeleton", "GiantSkeletonBomb"),
                            ("MightyMiner", "MightyMinerBomb"), ("BombTower", "BombTowerBomb"), ("SkeletonBalloon", "Skeleton"),
                            ("IceWizard", "IceWizardHeroFloatingCube"), ("Phoenix", "PhoenixEgg"),
                            ("Witch", "Witch_EV1_Healing_Skeleton"), ("Musketeer", "MusketeerTurret")):
            self.assertFalse(name_maps.is_card_own_object(card, thing), thing)
        for card, unit in (("Balloon", "Balloon"), ("Balloon", "BalloonHero"), ("BombTower", "BombTower"), ("Bomber", "Bomber_EV1"),
                           ("Skeletons", "Skeleton"), ("SkeletonArmy", "Skeleton"), ("Musketeer", "MusketeerHero"),
                           ("SkeletonBalloon", "SkeletonBalloon_EV1"), ("SkeletonKing", "SkeletonKing"), ("IceSpirits", "IceSpirits_EV1")):
            self.assertTrue(name_maps.is_card_own_object(card, unit), unit)

    def test_training_camp_is_recognised(self):
        import light_app
        refs = [{"root": "manager", "off": 168, "sub": 184, "name": "TrainingCamp", "gid": 15000001}]
        self.assertEqual(B.arena_of_refs(refs), B.TRAINING_CAMP)
        self.assertEqual(light_app._mode_label({"battle_refs": refs}), "Training Camp")

    def test_one_payment_frees_one_ability(self):
        t = B.PendingActionTracker(owner=0)
        t.spend_ability(1, 8, now=1.0)
        t.spend_ability(1, 8, now=1.1)
        frame = lambda e: {"players": [{"owner": 0, "elixir": e, "hand": []}], "objects": []}   # noqa: E731
        t.reconcile(frame(7.05), now=1.3)
        self.assertEqual(len(t.ability_spend), 1)
        t.reconcile(frame(6.05), now=1.5)
        self.assertEqual(len(t.ability_spend), 0)


if __name__ == "__main__":
    unittest.main()
