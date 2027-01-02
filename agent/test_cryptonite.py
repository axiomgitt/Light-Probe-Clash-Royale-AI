"""CRYPtonite: the author's own draw, its memory, the move really given, detection. No emulator, nothing is tapped.
The tests that need the network are skipped when modele/CRYPtonite*.onnx is not installed."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import numpy as np  # noqa: E402

import cryptonite_adapter as C  # noqa: E402
import golemsmash_adapter as g  # noqa: E402
import light_bridge as b  # noqa: E402
import light_launcher as L  # noqa: E402
import model_catalog as MC  # noqa: E402
from test_golemsmash_140 import Reader, frame  # noqa: E402

MODEL = next(iter(sorted((HERE.parent / "modele").glob("CRYPtonite*.onnx"), reverse=True)), None)
META = json.loads((HERE.parent / "third_party" / "golemsmash" / "metadata.json").read_text("utf-8"))
_LOADED = []


def loaded():
    if not _LOADED:
        _LOADED.append(b._load_model(MODEL, "cpu"))
    return _LOADED[0]


class Net:
    """Stands for the network: writes down what it is given and plays the first open card on its first open tile, or waits."""

    def __init__(self, wait=False):
        self.wait, self.seen, self.asked = wait, [], []

    def run(self, _names, feeds):
        self.seen.append({k: v.copy() for k, v in feeds.items()})
        m = feeds["masks"][0]
        slot = next((k for k in range(4) if m[1 + k * 576:577 + k * 576].any()), None)
        first, tiles = np.full((1, 7), -1e9, np.float32), np.full((1, 4, 576), -1e9, np.float32)
        first[0, 0] = -60.0
        self.asked.append(0)
        if slot is None or self.wait:
            first[0, 0] = 0.0
        else:
            tile = int(np.flatnonzero(m[1 + slot * 576:577 + slot * 576])[0])
            first[0, 1 + slot], tiles[0, slot, tile] = 0.0, 0.0
            self.asked[-1] = 1 + slot * 576 + tile
        return [first, tiles, feeds["memory"] + 1]


def fake(net):
    return C.CryptoniteLoaded(sess=net, metadata=META, names=META["vocabulary"]["names"], buff_names=META["vocabulary"]["buff_names"],
                              deck=[""], deck_slots=[], checkpoint_sha256="0" * 64, level=16, memory_ints=2902, temperature=0.1)


def play(s, raws):
    from native_runner.training.v4.factory import production_semantic_bundle
    bundle, out = production_semantic_bundle(), []
    pend, ev, opp = b.GolemPendingActionTracker(owner=s.owner), b.EventTracker(), b.OpponentDeckTracker(1 - s.owner)
    for raw in raws:
        o = b.build_observation(raw, s.owner, bundle, b.RULESET_ID, pending_tracker=pend, event_tracker=ev, opponent_tracker=opp)
        if not out:
            s.start_episode(o)
        s.raw = raw
        out.append(s.decide(o))
    return out


def readme_draw(first, tiles, rng, temperature=0.1):
    """`decide` of the author's README, for one player."""
    def draw(logp):
        p = np.exp((logp.astype(np.float64) - logp.max()) / temperature)
        return int(rng.choice(len(p), p=p / p.sum()))
    if first[1:].max() < -1e8 or rng.random() < np.exp(first[0]):
        return 0
    move = draw(first[1:])
    return 1 + move * 576 + draw(tiles[move]) if move < 4 else 2305 + move - 4


def match(owner, net, touch_play=None, dry_run=False, tally=None, **patches):
    """The whole loop of the bridge on a made-up battle: only the network and the finger are not real."""
    from native_runner.training.v4.factory import production_semantic_bundle
    touch = b.Touch("no-adb", "no-serial", b.Geometry(), dry_run=True)
    touch.dry_run = dry_run
    if touch_play:
        touch.play = lambda o, slot, col, row, use_swipe=False: touch_play(slot, col, row)
    args = b.parse_args(["--checkpoint", "x.onnx"])
    args.no_record = True
    with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"LIGHT_GS_BP_WAKE": "1"}), \
            mock.patch.object(b, "wait_for_battle", return_value=frame(95, owner)), \
            mock.patch.object(b, "_read_battle_info", return_value={}), \
            mock.patch("native_runner.rich_telemetry_adapter.bind_rich_telemetry", lambda raw, rich: None), \
            mock.patch.object(b.TickPacer, "wait_from", lambda *a: 0.0), \
            mock.patch.object(b, "_compute_breakpoint_watch", side_effect=AssertionError("no decision in between")), \
            mock.patch.multiple(b, **{"_write_overlay": lambda *a: None, **patches}):
        b.run_single_match(args, probe=Reader(owner, 40), gate=NS(verify_tick=lambda s: None), identity={"attestation": {}},
                           loaded=fake(net), bundle=production_semantic_bundle(), geometry=b.Geometry(), touch=touch, out=Path(td),
                           force_owner=owner, tally=tally)
        log = [json.loads(x) for x in (Path(td) / "decisions.jsonl").read_text("utf-8").splitlines()]
    assert not [d for d in log if "error" in d], log[:2]
    return net.asked[:-1], [int(f["last_action"][0]) for f in net.seen[1:]]        # a move, and what is said of it one decision later


class Draw(unittest.TestCase):
    def test_same_as_the_readme(self):
        """The same random numbers give the same action, whatever the settings of GolemSmash are."""
        with mock.patch.dict(os.environ, {"LIGHT_GS_BEAT_TICKS": "2", "GOLEMSMASH_SPELL_TILE_MODE": "argmax",
                                          "LIGHT_GS_DONT_FREEZE_STEPS": "3", "LIGHT_GS_MICRO_V2": "1"}):
            s = C.CryptoniteSession(fake(Net()), owner=0)
        self.assertEqual((s.decision_ticks, s.temperature, s._micro_v2, s.dont_freeze_steps), (5, 0.1, None, 0))
        make, kinds = np.random.default_rng(7), set()
        for i in range(3000):
            m = np.zeros(g.N_ACTIONS, bool)
            m[0] = True
            for k in range(4):
                if make.random() < 0.6:
                    m[1 + k * 576:577 + k * 576] = make.random(576) < make.choice([0.01, 0.5])
            m[2305:] = make.random(2) < 0.2
            is_open = [m[1 + k * 576:577 + k * 576].any() for k in range(4)] + list(m[2305:])
            wait = make.random()
            first = np.concatenate([[np.log(wait)], np.where(is_open, np.log((1 - wait) * make.dirichlet(np.ones(6)) + 1e-12), -1e9)])
            tiles = np.where(m[1:2305].reshape(4, 576), np.log(make.dirichlet(np.ones(576), 4) + 1e-12), -1e9)
            first, tiles = first.astype(np.float32), tiles.astype(np.float32)
            s.rng = np.random.default_rng(i)
            got = s._sample(first.astype(np.float64), tiles.astype(np.float64), m, [28000000] * 4)
            self.assertEqual(got, readme_draw(first, tiles, np.random.default_rng(i)))
            kinds.add(0 if not got else 1 if got < 2305 else 2)
        self.assertEqual(kinds, {0, 1, 2})


class Memory(unittest.TestCase):
    def test_given_back_at_every_decision_and_empty_in_a_new_battle(self):
        net = Net(wait=True)
        s = C.CryptoniteSession(fake(net), owner=0)
        frames = [frame(100 + 5 * k, 0, elixir=1.0 if k < 3 else 9.0) for k in range(6)]
        for _battle in range(2):
            net.seen.clear()
            play(s, frames)
            self.assertEqual(net.seen[0]["masks"][0].sum(), 1)            # only waiting is legal: it is asked all the same
            self.assertEqual([int(f["memory"][0, 0]) for f in net.seen], [0, 1, 2, 3, 4, 5])
            self.assertEqual([int(f["last_action"][0]) for f in net.seen], [0] * 6)
            self.assertEqual({(f["memory"].shape, f["memory"].dtype.name, f["last_action"].dtype.name) for f in net.seen},
                             {((1, 2902), "int32", "int64")})

    def test_the_same_battle_goes_on_after_an_interruption(self):
        """The bridge makes a new session then. Another battle, or the other side, starts from nothing."""
        for owner in (0, 1):
            tally, net = {}, Net(wait=True)
            match(owner, net, tally=tally)
            told = int(net.seen[-1]["memory"][0, 0]) + 1
            self.assertGreater(told, 5)
            for change, want in (({"tick": 90}, told), ({}, 0), ({"tick": 90, "session": (1 - owner, *tally["session"][1:])}, 0)):
                again = Net(wait=True)
                match(owner, again, tally={**tally, **change})
                self.assertEqual(int(again.seen[0]["memory"][0, 0]), want)

    def test_a_decision_that_fails_keeps_what_was_not_told_yet(self):
        s = C.CryptoniteSession(fake(Net()), owner=0)
        s._net.last_action = 700
        with self.assertRaises(ZeroDivisionError), mock.patch.object(g.GolemSmashSession, "_encode", side_effect=ZeroDivisionError):
            s.decide(NS(tick=100, players=[], entities=[], towers=[]))
        self.assertEqual(s._net.last_action, 700)


class LastAction(unittest.TestCase):
    """Through the real loop of the bridge, on both sides."""

    def check(self, want, touch_play=None, **kw):
        for owner in (0, 1):
            asked, told = match(owner, Net(), touch_play, **kw)
            self.assertGreater(sum(a > 0 for a in asked), 0)
            for a, t in zip(asked, told):
                self.assertEqual(t, want(a, owner) if a else 0)
        return asked, told

    def test_played(self):
        self.check(lambda a, _o: a, lambda slot, col, row: {"cell": (col, row), "dry_run": False, "mode": "tap"})

    def test_waited(self):
        self.assertEqual(set(match(0, Net(wait=True))[1]), {0})

    def test_failed_tap(self):
        self.check(lambda a, _o: 0, lambda *a: {"mode": "adb_failed", "failed": True, "dry_run": False})

    def test_refused_by_the_tile_guard(self):
        asked, told = match(0, Net(), lambda slot, col, row: {"cell": (col, row), "dry_run": False}, _tile_is_refused=lambda *a: True)
        moves = [(a, t) for a, t in zip(asked, told) if a]
        self.assertEqual([t for _a, t in moves[:4]], [0] * 4)             # the guard gives up after 4 in a row
        self.assertEqual(moves[4][0], moves[4][1])

    def test_only_watching(self):
        self.check(lambda a, _o: 0, dry_run=True)

    def test_moved_to_another_tile(self):
        import placement_guard
        with mock.patch.object(placement_guard, "guard_placement", lambda card, col, row, *a, **k: (8, row, "moved")):
            self.check(lambda a, owner: a - (a - 1) % 18 + (9 if owner == 0 else 8),
                       lambda slot, col, row: {"cell": (col, row), "dry_run": False})

    def test_ability(self):
        s = C.CryptoniteSession(fake(Net()), owner=1)
        for k in (1, 2):
            s._net.last_action = 0
            s.note_given(NS(hand_slot=None, metadata={"ability_slot": k}), {"dry_run": False})
            self.assertEqual(s._net.last_action, 2304 + k)

    def test_a_tap_the_game_never_confirmed(self):
        """With --sync-confirm only: the tap was sent, tried again, and the card is still in the hand."""
        s = C.CryptoniteSession(fake(Net()), owner=0)
        move = NS(hand_slot=1, metadata={}, target_grid=(4, 10))
        for confirmed, told in ((False, False), (True, True), ("pending", True)):
            s._net.last_action = 0
            s.note_given(move, {"dry_run": False, "confirmed": confirmed})
            self.assertEqual(s._net.last_action > 0, told)

    def test_a_mirror_copies_the_last_card_really_played(self):
        s = C.CryptoniteSession(fake(Net()), owner=0)
        with mock.patch.object(g.GolemSmashSession, "decide", lambda self, o, force_act=False: setattr(self, "_last_played_card_name", o)):
            for card, given, want in (("Golem", True, "Golem"), ("Fireball", False, "Golem"), ("Zap", True, "Zap"), ("Zap", False, "Zap")):
                s.decide(card)
                s._net.last_action = int(given)
                with mock.patch.object(g.GolemSmashSession, "decide", lambda self, o, force_act=False: self._last_played_card_name):
                    self.assertEqual(s.decide(None), want)            # a decision to wait: nothing new is chosen
                s._net.last_action = 0

    def test_a_move_not_given_holds_nothing_back(self):
        """Its card and its elixir are free at the next decision, a given one waits for the game."""
        for given in (False, True):
            net = Net()
            s = C.CryptoniteSession(fake(net), owner=0)
            first, second = frame(200, 0), frame(205, 0)
            from native_runner.training.v4.factory import production_semantic_bundle
            tr = dict(pending_tracker=b.PendingActionTracker(owner=0), event_tracker=b.EventTracker(), opponent_tracker=b.OpponentDeckTracker(1))
            for i, raw in enumerate((first, second)):
                o = b.build_observation(raw, 0, production_semantic_bundle(), b.RULESET_ID, **tr)
                if not i:
                    s.start_episode(o)
                s.raw = raw
                d = s.decide(o)
                if not i and given:
                    s.note_given(d.decoded.actions[0], {"dry_run": False})
            slot = (net.asked[0] - 1) // 576
            self.assertEqual(int(net.seen[1]["observations"][0, g.H["hand_pending"] + slot]), int(given))
            self.assertEqual(bool(net.seen[1]["observations"][0, g.H["elixir_reserved"]]), given)


class HitTimers(unittest.TestCase):
    """When each unit hits next: what the reader gives reaches the model, for both players' units and towers."""

    def timers(self, owner, timed=True):
        net = Net(wait=True)
        raw = frame(200, owner)
        want = {}
        for k, o in enumerate(x for x in raw["objects"] if "hp" in x):
            if timed:
                o["attackMs"], o["loadMs"] = 1000 + k, 50 * (k + 1)
                want[1000 + k] = 50 * (k + 1)
        play(C.CryptoniteSession(fake(net), owner=owner), [raw])
        rows = net.seen[0]["observations"][0, 224:].reshape(200, 34)
        got = {int(r[g.E["attack_ms"]]): int(r[g.E["load_ms"]]) for r in rows if r[g.E["attack_ms"]]}
        return got, want

    def test_given(self):
        for owner in (0, 1):
            got, want = self.timers(owner)
            self.assertGreater(len(want), 5)
            self.assertEqual(got, want)

    def test_nothing_without_the_reading(self):
        self.assertEqual(self.timers(0, timed=False)[0], {})


class Detection(unittest.TestCase):
    def test_by_content(self):
        def entry(k, v):
            e = b"\x0a" + bytes([len(k)]) + k + b"\x12" + bytes([len(v)]) + v
            return b"\x72" + bytes([len(e)]) + e
        level = entry(b"crforge.level", b"16")
        with tempfile.TemporaryDirectory() as td:
            for name, body, want in (
                    ("golemsmash_s90.onnx", entry(b"crforge.name", b"CRYPtonite v0.5") + level, L.BRIDGE_CRYPTONITE),
                    ("CRYPtonite.onnx", entry(b"crforge.metadata", b"{}") + level, L.BRIDGE_GOLEMSMASH),
                    ("other.onnx", entry(b"crforge.name", b"Another") + level, L.BRIDGE_GOLEMSMASH),
                    ("cut.onnx", b"\x0a\x0ccrforge.name\x12", L.BRIDGE_GOLEMSMASH), ("empty.onnx", b"", L.BRIDGE_GOLEMSMASH),
                    ("CRYPtonite.pt", entry(b"crforge.name", b"CRYPtonite v0.5"), L.BRIDGE_LIGHT_V4)):
                p = Path(td) / name
                p.write_bytes(body and b"x" * (3 << 20) + body)
                self.assertEqual(L.detect_checkpoint_bridge(p), want, name)
                self.assertEqual(C.is_cryptonite_checkpoint(p), want == L.BRIDGE_CRYPTONITE, name)
        self.assertFalse(C.is_cryptonite_checkpoint(HERE / "no_such_file.onnx"))

    def test_installed_models(self):
        for p in (HERE.parent / "modele").glob("*.onnx"):
            want = L.BRIDGE_CRYPTONITE if p.name.startswith("CRYPtonite") else L.BRIDGE_GOLEMSMASH
            self.assertEqual(L.detect_checkpoint_bridge(p), want, p.name)

    def test_names_and_catalog(self):
        import light_app
        import telemetry_uploader as T
        old, e = MC.entry("cryptonite-v0.5"), MC.entry("cryptonite-v0.6")
        self.assertTrue(old["sha256"] != e["sha256"] and old["file"] != e["file"])
        self.assertIn("/resolve/6e7163c49c5071b8f0346a6d1e5b0c1f5fc3adb1/CRYPtonite-v0.6.onnx", e["url"])
        self.assertEqual(L.bridge_meta(L.BRIDGE_CRYPTONITE)[:2], (e["bridge_tag"], C.CryptoniteSession.__name__))
        self.assertIn("/resolve/5d4f3053c192e7f42b7f718d1998b10e43b60604/", old["url"])      # one exact version, not "the latest"
        self.assertIn("/resolve/main/", MC.entry("golemsmash-v3")["url"])
        self.assertIn(L.BRIDGE_CRYPTONITE, light_app.BRIDGES)
        self.assertEqual(L.expected_deck_for_model("x.onnx", L.BRIDGE_CRYPTONITE), ("Any deck", set()))
        self.assertEqual(b.model_bridge_name(C.CryptoniteLoaded), "CRYPtonite")
        self.assertTrue(T.is_public_model_match({"recorded_by": "ai:x.onnx", "model_bridge": "CRYPtonite", "checkpoint_sha256": e["sha256"]},
                                                set(T.catalog_models())))

    def test_no_golem_deck_warning(self):
        self.assertIsNone(b._gs_deck_note(C.CryptoniteSession(fake(Net()), owner=0), fake(Net()), frame(200, 0), 0))


@unittest.skipUnless(MODEL, "modele/CRYPtonite*.onnx is not installed")
class Network(unittest.TestCase):
    def test_loaded(self):
        m = loaded()
        self.assertTrue(m.is_cryptonite and m.is_golemsmash)
        self.assertEqual((m.level, m.temperature, m.memory_ints), (16, 0.1, 2902))
        s = C.CryptoniteSession(m, owner=0)
        self.assertGreaterEqual(sum(s._card_vid(cid) >= 0 for cid in s.T["name"]), 120)        # the cards it has a number for

    def test_golemsmash_file_is_refused(self):
        other = next(iter(sorted((HERE.parent / "modele").glob("golemsmash*.onnx"))), None)
        if other is None:
            self.skipTest("no GolemSmash model installed")
        with self.assertRaises(ValueError):
            C.load_cryptonite(other)

    def test_both_sides_and_its_own_list_of_moves(self):
        """The network writes the move it is told in its memory: the right card, on the right tile, at the tick it was given."""
        for owner in (0, 1):
            s = C.CryptoniteSession(loaded(), owner=owner)
            d = play(s, [frame(200, owner)])[0]
            self.assertTrue(0.0 <= d.viz["act_prob"] <= 1.0)
            s.note_given(NS(hand_slot=1, metadata={}, target_grid=(4, 10)), {"dry_run": False})
            from native_runner.training.v4.factory import production_semantic_bundle
            raw = frame(205, owner)
            o = b.build_observation(raw, owner, production_semantic_bundle(), b.RULESET_ID, pending_tracker=b.PendingActionTracker(owner=owner),
                                    event_tracker=b.EventTracker(), opponent_tracker=b.OpponentDeckTracker(1 - owner))
            s.raw = raw
            s.decide(o)
            memory = s._net.memory[0].tolist()
            tile = (13500, 10500) if owner == 0 else (4500, 21500)
            i = next(i for i in range(len(memory) - 1) if tuple(memory[i:i + 2]) == tile)
            self.assertIn(200, memory[i:i + 4])
            self.assertIn(loaded().names.index("MiniPekka"), memory[i - 5:i])

    def test_same_picture_from_both_sides(self):
        a, z = (play(C.CryptoniteSession(loaded(), owner=o), [frame(200, o)])[0] for o in (0, 1))
        self.assertAlmostEqual(a.viz["act_prob"], z.viz["act_prob"], places=2)

    def test_health_bars_follow_the_model_file(self):
        meta, s = loaded().metadata["fields"], C.CryptoniteSession(loaded(), owner=0)
        self.assertEqual([meta["enums"]["bar_rule"][str(k)] for k in (C.NEVER_A_BAR, *C.HIDDEN_BARS)], ["never", "damaged", "damaged_rolling"])
        self.assertTrue({"GoblinHero", "RoyalHog_EV1", "Recruit_EV1", "WizardHero_air"} <= s.T["hide_bar"])
        self.assertIn("IceWizardHeroFloatingCube", s.T["no_bar"])
        self.assertFalse({"Golem", "HogRider", "Knight"} & (s.T["hide_bar"] | s.T["no_bar"]))
        self.assertNotIn("GoblinHero", g._tables()["hide_bar"])            # GolemSmash keeps its own list

    def test_hit_points_are_shown_at_level_16(self):
        d = play(C.CryptoniteSession(loaded(), owner=0), [frame(200, 0)])[0]
        self.assertAlmostEqual(int(d.encoded[g.H["towers"] + 1]), g._king_max_hp(16), delta=20)
        self.assertEqual(set(d.encoded[g.H["deck_level"]:g.H["deck_level"] + 8].tolist()), {16})


if __name__ == "__main__":
    unittest.main()
