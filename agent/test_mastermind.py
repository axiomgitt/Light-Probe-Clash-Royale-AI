"""Mastermind v1: detection, columns, card names, both sides of the arena, late start. No emulator, nothing is tapped.
The tests that need the model are skipped when modele/mastermind_v1.pt is not installed."""
import copy
import json
import sys
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import numpy as np  # noqa: E402

import golemsmash_adapter as g  # noqa: E402
import light_bridge as b  # noqa: E402
import light_launcher as L  # noqa: E402
import mastermind_adapter as M  # noqa: E402
import model_catalog as MC  # noqa: E402
from test_light_bridge import _sample_raw  # noqa: E402

MODEL = HERE.parent / "modele" / "mastermind_v1.pt"
DECK = (26000043, 26000018, 28000008, 26000087, 26000048, 28000000, 26000009, 26000013)
_LOADED = []
HOG26 = {26000021: "HogRider", 26000014: "Musketeer", 27000000: "Cannon", 28000000: "Fireball", 28000011: "Log", 26000010: "Skeletons",
         26000038: "IceGolemite", 26000030: "IceSpirits"}


def loaded():
    if not _LOADED:
        _LOADED.append(b._load_model(MODEL, "cpu"))
    return _LOADED[0]


def frame(tick, owner, elixir=9.0):
    raw = _sample_raw(tick, elixir=elixir)
    for o in raw["objects"]:
        if o["kind"].startswith("tower"):
            o["dataGlobalId"] += 30000000
        if owner:
            o["owner"] ^= 1
            o["x"], o["y"] = 18000 - o["x"], 32000 - o["y"]
    deck = [{"cardId": c, "deckSlot": i, "cardParameter": 1 if i in (0, 2) else 2 if i == 1 else 0} for i, c in enumerate(DECK)]
    me = {"owner": owner, "elixir": elixir, "nextCard": {"cardId": DECK[4]}, "deck": deck,
          "cycle": [{"cardId": c} for c in DECK[4:]],
          "hand": [{**deck[k], "handIndex": k, "cost": (6, 4, 2, 4)[k]} for k in range(4)]}
    foe = {"owner": 1 - owner, "elixir": 0.0, "hand": [], "deck": [], "cycle": []}
    raw["players"] = [me, foe] if owner == 0 else [foe, me]
    raw.update(ended=False, winner=None, crownsRaw=[0, 0])
    return raw


def session(owner):
    return M.MastermindSession(loaded(), owner=owner)


def production():
    from native_runner.training.v4.factory import production_semantic_bundle
    return production_semantic_bundle()


def play(s, frames):
    from native_runner.training.v4.factory import production_semantic_bundle
    bundle, out = production_semantic_bundle(), []
    pend, ev, opp = b.PendingActionTracker(owner=s.owner), b.EventTracker(), b.OpponentDeckTracker(1 - s.owner)
    for raw in frames:
        o = b.build_observation(raw, s.owner, bundle, b.RULESET_ID, pending_tracker=pend, event_tracker=ev, opponent_tracker=opp)
        if not out:
            s.start_episode(o)
        s.raw = raw
        out.append(s.decide(o))
    return out


class Columns(unittest.TestCase):
    def test_header_is_crforge_schema_4(self):
        sc = json.loads((HERE.parent / "third_party" / "golemsmash" / "metadata.json").read_text("utf-8"))
        sc = sc.get("schema", sc)
        want = {}
        for i, n in enumerate(sc["header_fields"]):
            want.setdefault(n, []).append(i)
        for k, cols in M._header().items():
            self.assertEqual(list(cols), want.get(k), k)
        self.assertEqual(list(g.E), sc["entity_fields"])

    def test_catalog(self):
        e = MC.entry("mastermind-v1") if hasattr(MC, "entry") else next(e for e in MC.CATALOG if e["id"] == "mastermind-v1")
        self.assertEqual(e["bridge_tag"], L.bridge_meta(L.BRIDGE_MASTERMIND)[0])
        self.assertIn("/raw/ca07ef4e", e["url"])          # one exact version, not "the latest"

    def test_other_files_are_not_mastermind(self):
        self.assertFalse(M.is_mastermind_checkpoint(HERE / "light_app.py"))
        self.assertFalse(M.is_mastermind_checkpoint(HERE / "no_such_file.pt"))

    def test_a_model_trained_further_from_it_is_recognised(self):
        """Hog 2.6 Specialist has Mastermind's network and its settings, but not the name of the format."""
        settings = b"config architecture mastermind_v1 feature_revision mastermind-v1 state_dict"
        for data, want in ((b"mastermind-actor-v1", True), (settings, True), (settings.replace(b"mastermind_v1", b"other_v1"), False)):
            with tempfile.TemporaryDirectory() as t:
                p = Path(t) / "best.pt"
                with zipfile.ZipFile(p, "w") as z:
                    z.writestr("best/data.pkl", data)
                self.assertEqual(M.is_mastermind_checkpoint(p), want)
                self.assertEqual(L.detect_checkpoint_bridge(p) == L.BRIDGE_MASTERMIND, want)

    def test_hog_specialist_catalog_and_deck(self):
        for v in ("0.1", "0.2"):
            e = MC.entry(f"hog26-specialist-v{v}")
            self.assertEqual((e["bridge_tag"], e["deck"]), ("Mastermind", "Hog 2.6"))
            self.assertRegex(e["url"], r"/raw/[0-9a-f]{40}/")
            self.assertEqual(L.expected_deck_for_model(e["file"], L.BRIDGE_MASTERMIND), ("Hog 2.6", set(HOG26)))
        self.assertEqual(L.expected_deck_for_model("mastermind_v1.pt", L.BRIDGE_MASTERMIND), ("Any deck", set()))


@unittest.skipUnless(MODEL.is_file(), "modele/mastermind_v1.pt is not installed")
class Model(unittest.TestCase):
    def test_detected(self):
        self.assertTrue(M.is_mastermind_checkpoint(MODEL))
        self.assertEqual(L.detect_checkpoint_bridge(MODEL), L.BRIDGE_MASTERMIND)
        self.assertTrue(loaded().is_mastermind)

    def test_every_card_and_ability_has_its_name(self):
        s = session(0)
        enc, vocab = loaded().bot.enc, loaded().bot.bundle.vocab
        known = [(cid, n) for cid, n in s.T["name"].items() if n in vocab.card_to_id]
        self.assertGreaterEqual(len(known), 120)
        for cid, n in known:
            self.assertEqual(vocab.cards[enc.n2card[s._card_vid(cid)]], n)
            for key in ("hero_carrier", "champ_unit"):
                if s.T[key].get(cid):
                    self.assertEqual(vocab.cards[enc.n2ab_card[s._vid(s.T[key][cid])]], n)

    def test_both_sides(self):
        for owner in (0, 1):
            s = session(owner)
            for d in play(s, [frame(95 + 5 * k, owner) for k in range(30)]):
                self.assertTrue(0.0 <= d.viz["act_prob"] <= 1.0)
                self.assertTrue(d.mask[s._brain.action])
                for a in d.decoded.actions:
                    if a.kind.name == "PLAY_CARD":
                        self.assertTrue(0 <= a.target_grid[0] < 18 and 0 <= a.target_grid[1] < 32)
            enc, vocab = loaded().bot.enc, loaded().bot.bundle.vocab
            self.assertEqual(enc.deck_arr["form"][0].tolist(), [1, 2, 1, 0, 0, 0, 0, 0])
            self.assertEqual(vocab.cards[enc.canon_abilities[0][0]], "MiniPekka")
            xy = list(zip(enc.tower_x[0].tolist(), enc.tower_y[0].tolist()))
            for got, want in zip(xy, M.TOWER_XY):
                self.assertLessEqual(abs(got[0] - want[0]) + abs(got[1] - want[1]), 1500)

    def test_same_picture_from_both_sides(self):
        a, z = (play(session(o), [frame(200, o)])[0] for o in (0, 1))
        self.assertAlmostEqual(a.viz["act_prob"], z.viz["act_prob"], places=2)

    def test_joining_after_a_tower_fell(self):
        for owner in (0, 1):
            frames = [frame(2000 + 5 * k, owner) for k in range(3)]
            for f in frames:
                gone = next(o for o in f["objects"] if o["kind"].startswith("tower") and "king" not in o["kind"] and o["owner"] != owner)
                f["objects"].remove(gone)
            play(session(owner), frames)
            enc = loaded().bot.enc
            self.assertTrue(enc.tower_xy_known[0])
            self.assertEqual(sorted(enc.tower_x[0].tolist()), [3500, 3500, 9000, 9000, 14500, 14500])
            self.assertTrue((enc.tower_ent[0] > 1).all())

    def test_new_match_forgets_the_last_one(self):
        s = session(0)
        play(s, [frame(95 + 5 * k, 0) for k in range(5)])
        self.assertEqual(int(loaded().bot.hist.step_cpu[0]), 5)
        play(s, [frame(95, 0)])
        self.assertEqual(int(loaded().bot.hist.step_cpu[0]), 1)

    def test_a_move_that_was_not_played_is_forgotten(self):
        for how in ("touch failed", "blocked", "never landed", "played"):
            s = session(0)
            enc = loaded().bot.enc
            play(s, [frame(95, 0)])
            first = {k: getattr(enc, k).copy() for k in M.LAST_MOVE}
            act = s._brain.bot.act

            def chosen(*a):                    # the author's own line, with a card chosen for sure
                act(*a)
                for k, v in first.items():
                    getattr(enc, k)[:] = v
                enc.record_action(0, 1, 40, 1, np.array([5, 6, 7, 8]))
                return np.array([1 + 576 + 40])
            with mock.patch.object(s._brain.bot, "act", chosen):
                s._last_played_card_name = "Golem"
                raw = frame(100, 0)
                o = b.build_observation(raw, 0, production(), b.RULESET_ID, pending_tracker=b.PendingActionTracker(owner=0),
                                        event_tracker=b.EventTracker(), opponent_tracker=b.OpponentDeckTracker(1))
                s.raw = raw
                s.decide(o)
            self.assertEqual(int(enc.last_played_card[0]), 6, how)
            if how == "never landed":
                s.note_given(None, {"confirmed": "pending"})
                s.note_lost([SimpleNamespace(requested_tick=60)])
                self.assertEqual(int(enc.last_played_card[0]), 6)          # another card
                s.note_lost([SimpleNamespace(requested_tick=100)])
            else:
                s.note_given(None, {"confirmed": "pending"} if how == "played" else {"failed": True})
            same = all((getattr(enc, k) == v).all() for k, v in first.items())
            self.assertEqual(same, how != "played", how)
            self.assertEqual(s._last_played_card_name == "Golem", how != "played", how)

    def test_the_same_battle_goes_on_after_an_interruption(self):
        s = session(0)
        play(s, [frame(95 + 5 * k, 0) for k in range(5)])
        kept, bot = s.keep(), loaded().bot
        t = session(0)
        t.start_episode(b.build_observation(frame(200, 0), 0, production(), b.RULESET_ID))
        self.assertEqual(int(bot.hist.step_cpu[0]), 0)
        t.resume(kept)
        self.assertEqual((int(bot.hist.step_cpu[0]), int(bot.step_count[0]), t._begun), (5, 5, True))
        raw = frame(200, 0)
        t.raw = raw
        t.decide(b.build_observation(raw, 0, production(), b.RULESET_ID))
        self.assertEqual(int(bot.hist.step_cpu[0]), 6)
        u = session(1)
        u.resume(kept)                             # the other side: another battle
        self.assertFalse(u._begun)

    def test_unknown_unit_is_shown_as_unknown(self):
        f = [frame(200 + 5 * k, 0) for k in range(2)]
        n0 = int(play(session(0), copy.deepcopy(f))[-1].encoded[g.H["entity_count"]])
        for x in f:
            x["objects"].append({**next(o for o in x["objects"] if o["kind"] == "troop"), "nativeObjectId": 987654, "name": "BrandNewUnit",
                                 "cardId": 0, "deckCardId": 0, "dataGlobalId": 0, "owner": 1})
        d = play(session(0), f)[-1]
        n = int(d.encoded[g.H["entity_count"]])
        self.assertEqual(n, n0 + 1)
        rows = d.encoded[g.HEADER:g.HEADER + n * g.ENT].reshape(n, g.ENT)
        self.assertIn(loaded().names.index(M.OTHER), rows[:, g.E["row"]].tolist())

    def test_golem_corrections_are_off(self):
        s = session(0)
        self.assertIsNone(s._micro_v2)
        self.assertEqual((s.dont_freeze_steps, s.decision_ticks, s.L.level), (0, 5, 11))

    def test_real_levels_and_hit_points(self):
        """Our King 12, theirs 14, their unit 15: Mastermind must see that, not "everything is level 11"."""
        loaded().levels.clear()
        for owner in (0, 1):
            f = [frame(200 + 5 * k, owner) for k in range(2)]
            for x in f:
                for o in x["objects"]:
                    o["levelRaw"] = 11 if o["owner"] == owner else 13 if o["kind"].startswith("tower") else 14
            s = session(owner)
            d = play(s, f)[-1]
            enc = loaded().bot.enc
            self.assertEqual(enc.tower_lvl[0].tolist(), [12, 12, 12, 14, 14, 14])
            self.assertEqual(enc.deck_arr["level"][0].tolist(), [12] * 8)       # not played yet: the level of our King
            n = int(d.encoded[g.H["entity_count"]])
            rows = d.encoded[g.HEADER:g.HEADER + n * g.ENT].reshape(n, g.ENT)
            for r in rows[(rows[:, g.E["kind"]] == g.KIND_CHAR) & (rows[:, g.E["side"]] == 1) & (rows[:, g.E["row"]] >= 0)]:
                self.assertEqual(r[g.E["level"]], 15)
            real = {o["maxHp"] for o in f[-1]["objects"] if o["kind"].startswith("tower")}
            self.assertEqual(set(rows[rows[:, g.E["kind"]] == g.KIND_TOWER][:, g.E["max_hp"]].tolist()), real)

    def test_our_card_level_is_learned_and_kept(self):
        loaded().levels.clear()
        s = session(0)
        play(s, [frame(95, 0)])
        enc = loaded().bot.enc
        card = enc.vocab.card_to_id["MiniPekka"]
        row = loaded().names.index("MiniPekka")
        s._own_level(row, 13)
        s._own_level(row, 14)                                     # the same card played by a Mirror: one level higher
        self.assertEqual(int(enc.deck_arr["level"][0, enc.card_to_deck_pos[0, card]]), 13)
        play(session(0), [frame(95, 0)])                          # next battle: known from the start
        self.assertEqual(int(loaded().bot.enc.deck_arr["level"][0, 1]), 13)
        loaded().levels.clear()

    def test_speed_is_exact_when_a_picture_comes_late(self):
        from mastermind.features import UNIT_COL_VX, UNITS_START
        for gap in (4, 5, 6, 10):
            f = [frame(200, 0), frame(205, 0), frame(205 + gap, 0)]
            for x in f:
                o = next(o for o in x["objects"] if o["kind"] == "troop")
                o["y"] += 60 * (x["tick"] - 200)                  # 60 units a tick = 1.2 tile a second
            s, seen = session(0), []
            enc = loaded().bot.enc
            old = enc.encode_step
            enc.encode_step = lambda *a, **k: seen.append(old(*a, **k)) or seen[-1]
            play(s, f)
            nums = seen[-1]["nums"][0, UNITS_START:, UNIT_COL_VX:UNIT_COL_VX + 2]
            self.assertAlmostEqual(float(np.abs(nums).max()), 0.15, places=2, msg=f"{gap} ticks")

    def test_fast_network_is_the_author_network(self):
        import mastermind_fast as X
        self.assertIsNotNone(loaded().fast, "the fast network was not built")
        loaded().bot.bind(M._Vector(loaded().metadata))
        h = loaded().bot.hist
        self.assertLess(X._same(h, X.FastHistory(h, *loaded().fast)), X.MAX_DIFFERENCE)

    def test_fast_network_is_made_on_a_new_pc(self):
        """The first start, with nothing kept: PyTorch's converter changes from one version to another."""
        import mastermind_fast as X
        bot = loaded().bot
        bot.bind(M._Vector(loaded().metadata))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            fast = X.build(bot, bot.hist, 2, cache=Path(t))
            self.assertEqual(sorted(p.name.split("-")[0] for p in Path(t).iterdir()), ["step", "tiles"])
            self.assertLess(X._same(bot.hist, X.FastHistory(bot.hist, *fast)), X.MAX_DIFFERENCE)
            del fast

    def test_author_network_is_used_when_the_fast_one_fails(self):
        import mastermind_fast as X
        loaded()
        kept, X.build = X.build, lambda *a, **k: 1 / 0
        try:
            self.assertIsNone(M._fast(loaded().bot, loaded().metadata))
        finally:
            X.build = kept
        fast, loaded().fast = loaded().fast, None
        try:
            self.assertEqual(len(play(session(0), [frame(95 + 5 * k, 0) for k in range(3)])), 3)
        finally:
            loaded().fast = fast


class HogSpecialist(unittest.TestCase):
    def test_plays_its_deck_on_both_sides(self):
        """The same code with the other weights: loaded, fast network included, and it plays with the names of its own deck."""
        import mastermind_fast as X
        found = [p for v in ("0.1", "0.2") if (p := MODEL.with_name(f"hog26-specialist-v{v}.pt")).is_file()]
        if not found:
            self.skipTest("no Hog 2.6 Specialist in modele/")
        for path in found:
            self.assertEqual(L.detect_checkpoint_bridge(path), L.BRIDGE_MASTERMIND)
            x = b._load_model(path, "cpu")
            self.assertIsNotNone(x.fast, "the fast network was not built")
            x.bot.bind(M._Vector(x.metadata))
            self.assertLess(X._same(x.bot.hist, X.FastHistory(x.bot.hist, *x.fast)), X.MAX_DIFFERENCE)
            for owner in (0, 1):
                s = M.MastermindSession(x, owner=owner)
                self.assertEqual({c: s.T["name"].get(c) for c in HOG26}, HOG26)
                with mock.patch.object(sys.modules[__name__], "DECK", tuple(HOG26)):
                    frames = [frame(95 + 5 * k, owner) for k in range(40)]
                for d in play(s, frames):
                    self.assertTrue(0.0 <= d.viz["act_prob"] <= 1.0)
                    self.assertTrue(d.mask[s._brain.action])
                enc = x.bot.enc
                self.assertEqual({enc.vocab.cards[c] for c in range(len(enc.vocab.cards)) if enc.card_to_deck_pos[0, c] >= 0}, set(HOG26.values()))


if __name__ == "__main__":
    unittest.main()
