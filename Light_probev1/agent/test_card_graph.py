"""Tests: Light Probe on a graphics card. One decision is recorded once (a CUDA graph) and replayed, plain and
Hybrid; what the overlay shows is read after the replay; a recording that fails leaves the card usable the
ordinary way; a card that fails during a battle sends the battle to the processor.

No graphics card is needed: the recording itself is replaced by a stand-in, the model's own part runs on the
processor with untrained weights."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import torch

import light_bridge as B
import v4_view as V
from native_runner.contracts import ObservationTier, ObservationV1, PlayerStateV1
from native_runner.training.v4 import policy_session as PS
from native_runner.training.v4.factory import (build_episode_tensorizer_v4, build_production_model_v4,
                                               production_semantic_bundle)
from native_runner.training.v4.native_actions import DecodedActionSequenceV4

DECK = (26000001, 26000000, 28000000, 28000008, 26000014, 26000021, 27000000, 26000010)


def observation(tick: int = 90) -> ObservationV1:
    return ObservationV1(tier=ObservationTier.FAIR, owner=0, tick=tick, episode_id="card-graph-test",
                         players=(PlayerStateV1(owner=0, elixir_exact=6.0, elixir_visible=6.0, private_state_visible=True),
                                  PlayerStateV1(owner=1)))


class Settings:
    """What a session reads of a model before any decision."""
    delay_policy = "sample"
    ppo_rollout_sampling = True
    ppo_gate_temperature = 0.8
    ppo_action_temperature = 0.2
    ppo_continue_temperature = 1.0


class Actions:
    def validate(self, _config, *, candidate_count):
        pass


class Batch:
    candidates = SimpleNamespace(mask=torch.tensor([[True]]), variant=torch.tensor([[0]]))

    def to_model_input(self, _device):
        return self


class Tensorizer:
    actor_owner = 0
    config = catalog = object()
    deck = tuple(range(1, 9))
    card_costs: dict = {}
    ability_id_by_vocab_id: dict = {}
    perspective = SimpleNamespace(horizontal_mirror=False, hand_slot_permutation=(0, 1, 2, 3))

    def start_episode(self, *_a, **_k): pass
    def tensorize(self, *_a, **_k): return Batch()
    def record_action(self, *_a, **_k): pass


class Model(Settings):
    def __init__(self):
        self.ordinary = 0

    def initial_state(self, *_a, **_k):
        return "state"

    def act(self, *_a, **_k):
        self.ordinary += 1
        return SimpleNamespace(actions=Actions(), next_state="ordinary")


class Recording:
    """Stands for _DeterministicCudaGraphV4: `graph` is None until a recording has worked."""
    def __init__(self, recorded: bool, error: Exception | None = None):
        self.graph, self.error, self.broken, self.runs = (object() if recorded else None), error, False, 0

    def run(self, *_a, **_k):
        self.runs += 1
        if self.error:
            raise self.error
        return SimpleNamespace(actions=Actions(), next_state="recorded")


def session_with(recording: Recording) -> tuple[PS.PolicySessionV4, Model]:
    model = Model()
    session = PS.PolicySessionV4(model, Tensorizer(), device="cpu")     # the stand-in plays the card's part
    session._cuda_graph = recording
    session.start_episode(observation(), initial_elixir={0: 6.0, 1: 6.0})
    return session, model


class WhichRecordingTest(unittest.TestCase):
    def test_hybrid_is_recorded_too(self):
        model = Settings()
        plain = PS.PolicySessionV4(model, None, device="cuda")
        hybrid = PS.PolicySessionV4(model, None, device="cuda", sample=True)
        self.assertFalse(plain._cuda_graph.sample)
        self.assertTrue(hybrid._cuda_graph.sample)                     # before: no recording at all in Hybrid
        self.assertIsNot(plain._cuda_graph, hybrid._cuda_graph)

    def test_the_next_battle_uses_the_same_recording(self):
        model = Settings()
        first = PS.PolicySessionV4(model, None, device="cuda", sample=True)
        self.assertIs(PS.PolicySessionV4(model, None, device="cuda", sample=True)._cuda_graph, first._cuda_graph)

    def test_other_temperatures_are_another_recording(self):
        # a recording keeps the numbers it was made with: Stochastic after Hybrid must not draw with Hybrid's
        model = Settings()
        hybrid = PS.PolicySessionV4(model, None, device="cuda", sample=True)
        model.ppo_gate_temperature = model.ppo_action_temperature = 1.0
        self.assertIsNot(PS.PolicySessionV4(model, None, device="cuda", sample=True)._cuda_graph, hybrid._cuda_graph)

    def test_no_recording_on_the_processor_nor_when_tensors_are_checked(self):
        model = Settings()
        self.assertIsNone(PS.PolicySessionV4(model, None, device="cpu", sample=True)._cuda_graph)
        self.assertIsNone(PS.PolicySessionV4(model, None, device="cuda", validate_tensors=True)._cuda_graph)

    def test_a_recording_that_failed_is_not_tried_again(self):
        model = Settings()
        PS.PolicySessionV4(model, None, device="cuda")._cuda_graph.broken = True
        self.assertIsNone(PS.PolicySessionV4(model, None, device="cuda")._cuda_graph)
        self.assertIsNotNone(PS.PolicySessionV4(model, None, device="cuda", sample=True)._cuda_graph)   # the other one is


class RecordingTest(unittest.TestCase):
    def test_plain_takes_the_best_move_and_hybrid_draws(self):
        calls = []
        model = SimpleNamespace(act=lambda *a, **k: calls.append("best"),
                                sample_for_ppo_rollout=lambda *a, **k: calls.append("draw"))
        PS._DeterministicCudaGraphV4(torch.device("cpu"))._decide(model)
        PS._DeterministicCudaGraphV4(torch.device("cpu"), sample=True)._decide(model)
        self.assertEqual(calls, ["best", "draw"])

    def test_the_overlay_is_read_after_the_replay(self):
        recording = PS._DeterministicCudaGraphV4(torch.device("cpu"))
        model = SimpleNamespace(_last_viz_gate_probs=[1.0, 0.0], _last_viz_cand_probs=[1.0])
        recording._show(model)                                          # nothing kept: nothing touched
        self.assertEqual(model._last_viz_gate_probs, [1.0, 0.0])
        recording.viz = {"gate": torch.tensor([0.25, 0.75]), "cand": torch.tensor([0.5, 0.5, 0.0])}
        recording._show(model)
        self.assertEqual(model._last_viz_gate_probs, [0.25, 0.75])
        self.assertEqual(model._last_viz_cand_probs, [0.5, 0.5, 0.0])
        recording.viz["gate"][1] = 0.5                                  # a replay writes into the same tensors
        recording._show(model)
        self.assertEqual(model._last_viz_gate_probs[1], 0.5)


@mock.patch.object(PS, "decode_action_sequence_v4", lambda *_a, **_k: DecodedActionSequenceV4(owner=0))
class DecideTest(unittest.TestCase):
    def test_the_recording_is_used(self):
        session, model = session_with(Recording(recorded=False))
        session.decide(observation())
        self.assertEqual((session.state, model.ordinary, session.graph_error), ("recorded", 0, ""))

    def test_a_recording_that_fails_leaves_the_card_the_ordinary_way(self):
        recording = Recording(recorded=False, error=RuntimeError("CUDA error: operation failed due to a previous error during capture"))
        session, model = session_with(recording)
        session.decide(observation())                                   # this very decision is still made
        self.assertEqual((session.state, model.ordinary), ("ordinary", 1))
        self.assertIn("previous error during capture", session.graph_error)
        self.assertTrue(recording.broken)
        session.decide(observation(95))
        self.assertEqual((recording.runs, model.ordinary), (1, 2))      # not tried again

    def test_a_replay_that_fails_is_the_card_failing(self):
        session, model = session_with(Recording(recorded=True, error=RuntimeError("CUDA error: unspecified launch failure")))
        with self.assertRaises(RuntimeError):
            session.decide(observation())
        self.assertEqual(model.ordinary, 0)                             # not hidden behind a slower path

    def test_a_forced_play_does_not_use_the_recording(self):
        recording = Recording(recorded=True)
        session, _ = session_with(recording)
        with mock.patch.object(PS, "ShadowCandidateLegality") as legal:
            legal.return_value.candidate_mask.return_value = torch.tensor([[False]])   # nothing to force: the usual decision
            session.decide(observation(), force_act=True)
        self.assertEqual(recording.runs, 1)


class ModelTest(unittest.TestCase):
    """The real model, untrained, on the processor: what it keeps for the overlay while a graph is recorded."""

    @classmethod
    def setUpClass(cls):
        torch.manual_seed(0)
        cls.model = build_production_model_v4(device="cpu").eval()
        bundle = production_semantic_bundle()
        tensorizer = build_episode_tensorizer_v4(SimpleNamespace(deck0=DECK, deck1=(), tags={}), actor_owner=0)
        tensorizer.reject_unknown_public_semantics = False
        hand = [{"handIndex": i, "deckSlot": i, "cardId": c, "cost": 3, "cardParameter": 0} for i, c in enumerate(DECK[:4])]
        towers = [{"nativeObjectId": n + 1, "owner": n // 3, "kind": "tower-king" if n % 3 == 0 else "tower-princess", "cardId": -1,
                   "objectIndex": -1, "dataGlobalId": 35000000 + (n % 3 != 0), "x": (9000, 3500, 14500)[n % 3],
                   "y": ((3000, 6500, 6500), (29000, 25500, 25500))[n // 3][n % 3], "hp": 3000, "maxHp": 3000} for n in range(6)]
        raw = {"ok": True, "tick": 100, "ended": False, "winner": None, "crownsRaw": [0, 0],
               "players": [{"owner": 0, "elixir": 10.0, "hand": hand, "nextCard": {"cardId": DECK[4], "deckSlot": 4},
                            "deck": [{"deckSlot": i, "cardId": c, "cost": 3, "cardParameter": 0} for i, c in enumerate(DECK)],
                            "cycle": [{"cardId": c} for c in DECK[4:]]},
                           {"owner": 1, "elixir": 7.0, "hand": [], "nextCard": None, "deck": [], "cycle": []}],
               "objects": towers, "commands": []}
        view = V.V4View(0, bundle.card_specs, DECK)
        view.update(raw)
        obs = view.apply(B.build_observation(raw, 0, bundle, B.RULESET_ID))
        tensorizer.start_episode(obs, initial_elixir={0: 7.0, 1: 7.0})
        cls.batch = tensorizer.tensorize(obs, validate=False).to_model_input("cpu")
        cls.state = cls.model.initial_state(1, device=torch.device("cpu"))
        cls.start = torch.tensor([True])

    def decide(self, draw: bool = False):
        choose = self.model.sample_for_ppo_rollout if draw else self.model.act
        with torch.inference_mode():
            return choose(self.batch, self.state, episode_start=self.start, validate=False)

    def test_outside_a_recording_the_lists_are_copied_as_before(self):
        self.model._last_viz_gate_probs = self.model._last_viz_cand_probs = None
        self.decide()
        self.assertIsInstance(self.model._last_viz_gate_probs, list)
        self.assertEqual(len(self.model._last_viz_gate_probs), 2)
        self.assertIsInstance(self.model._last_viz_cand_probs, list)

    def test_during_a_recording_they_stay_tensors_of_the_same_numbers(self):
        for draw in (False, True):
            self.decide(draw)
            gate, cand = list(self.model._last_viz_gate_probs), list(self.model._last_viz_cand_probs)
            self.model._last_viz_gate_probs = self.model._last_viz_cand_probs = "untouched"
            self.model._viz_recorded = kept = {}
            try:
                self.decide(draw)
            finally:
                self.model._viz_recorded = None
            self.assertEqual(sorted(kept), ["cand", "gate"])
            self.assertTrue(all(isinstance(t, torch.Tensor) for t in kept.values()))
            self.assertEqual(self.model._last_viz_gate_probs, "untouched")   # no copy to the processor was made
            self.assertEqual(self.model._last_viz_cand_probs, "untouched")
            # the probabilities do not depend on what is drawn: the same numbers as the ordinary way
            self.assertTrue(torch.allclose(kept["gate"], torch.tensor(gate), atol=1e-6))
            self.assertTrue(torch.allclose(kept["cand"], torch.tensor(cand), atol=1e-6))

    def test_a_new_model_is_not_recording(self):
        self.assertIsNone(self.model._viz_recorded)


class BridgeTest(unittest.TestCase):
    def test_what_counts_as_the_card_failing(self):
        for message in ("RuntimeError: CUDA error: operation failed due to a previous error during capture",
                        "OutOfMemoryError: CUDA out of memory. Tried to allocate 20.00 MiB",
                        "RuntimeError: cuDNN error: CUDNN_STATUS_EXECUTION_FAILED",
                        "RuntimeError: Expected all tensors to be on the same device, but found cuda:0 and cpu"):
            self.assertTrue(B._card_failed("cuda", message), message)
            self.assertTrue(B._card_failed("cuda:0", message), message)
            self.assertFalse(B._card_failed("cpu", message), message)            # on the processor nothing is reloaded
        for message in ("ValueError: Required inputs (['hand']) are missing", "KeyError: 26000010", "BridgeError: battle reading lost"):
            self.assertFalse(B._card_failed("cuda", message), message)            # the game or the model: skipped as before

    def test_a_card_failure_during_a_decision_leaves_the_loop(self):
        # the decision loop used to skip every failed decision: with a dead card the AI stayed idle for the whole battle
        source = Path(B.__file__).read_text(encoding="utf-8")
        handler = source[source.index("except Exception as decide_err:"):]
        handler = handler[:handler.index("decision skipped")]
        self.assertIn("if _card_failed(args.device, msg):", handler)
        self.assertIn("raise", handler)


if __name__ == "__main__":
    unittest.main()
