"""Tests of the v1.4.0 audit fixes. Run from agent/: python -m unittest test_audit_fixes"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import light_app as A
import light_bridge as B
from rootless import rootless_probe as rp
from test_light_bridge import _sample_raw
from test_rootless import _probe
from test_stop_and_recovery import API, app


class HandTest(unittest.TestCase):
    """Just after a play one slot is empty: the other cards must keep their slot."""

    @classmethod
    def setUpClass(cls):
        from native_runner.training.v4.factory import production_semantic_bundle
        cls.bundle = production_semantic_bundle()

    def observation(self, empty):
        raw = _sample_raw(tick=200, elixir=10.0)
        me = raw["players"][0]
        self.full = {int(h["handIndex"]): int(h["cardId"]) for h in me["hand"]}
        me["hand"] = [h for h in me["hand"] if int(h["handIndex"]) != empty]
        return B.build_observation(raw, 0, self.bundle, B.RULESET_ID)

    def test_empty_slot(self):
        obs = self.observation(1)
        meta = obs.players[0].metadata
        cards = [self.full[0], 0, self.full[2], self.full[3]]
        self.assertEqual(list(meta["hand_cards_by_slot"]), cards)
        self.assertFalse(obs.action_mask.hand_slots[1])
        self.assertEqual(meta["hand_costs"][1], 0)
        self.assertEqual(dict(meta["hand_slot_by_card"]), {str(c): i for i, c in enumerate(cards) if c})

    def test_full_hand(self):
        obs = self.observation(None)
        self.assertEqual(list(obs.players[0].metadata["hand_cards_by_slot"]), list(obs.players[0].hand))


class PendingTest(unittest.TestCase):
    def two(self):
        t = B.PendingActionTracker(owner=0)
        for slot, cost, card in ((0, 3, 26000001), (1, 4, 26000002)):
            t.register(owner=0, hand_slot=slot, card_id=card, cost=cost, col=3, row=20, tick=100, pre_elixir=8.0,
                       pre_object_ids=frozenset(), now=0)
        return t

    @staticmethod
    def raw(elixir, hand, objects=()):
        return {"players": [{"owner": 0, "elixir": elixir, "hand": [{"handIndex": i, "cardId": c} for i, c in hand]},
                            {"owner": 1}], "objects": list(objects)}

    def slots(self, tracker, raw):
        return [p.hand_slot for p in tracker.reconcile(raw, now=.1)]

    def test_one_elixir_drop_is_one_play(self):
        t = self.two()
        self.assertEqual(self.slots(t, self.raw(5.0, [(0, 26000001), (1, 26000002)])), [0])
        self.assertEqual(t.reserved_elixir, 4)
        self.assertEqual(self.slots(t, self.raw(1.0, [(0, 26000001), (1, 26000002)])), [1])

    def test_the_slot_tells_which_one(self):
        self.assertEqual(self.slots(self.two(), self.raw(4.0, [(0, 26000001), (1, 26000009)])), [1])

    def test_a_unit_confirms_its_own_card(self):
        unit = {"owner": 0, "nativeObjectId": 77, "cardId": 26000002, "kind": "troop"}
        self.assertEqual(self.slots(self.two(), self.raw(8.0, [(0, 26000001), (1, 26000002)], [unit])), [1])

    def test_shots_and_other_plays_prove_nothing(self):
        t = B.PendingActionTracker(owner=0)
        t.register(owner=0, hand_slot=0, card_id=26000014, cost=4, col=3, row=20, tick=100, pre_elixir=8.0,
                   pre_object_ids=frozenset(), now=0)
        hand = [(0, 26000014)]
        shot = {"owner": 0, "nativeObjectId": 5, "cardId": 203000014, "kind": "spell", "landTick": -1}
        hog = {"owner": 0, "nativeObjectId": 6, "cardId": 26000021, "kind": "troop", "landTick": 102}
        mine = {"owner": 0, "nativeObjectId": 7, "cardId": 203000014, "kind": "troop", "landTick": 125}
        self.assertEqual(self.slots(t, self.raw(8.0, hand, [shot, hog])), [])
        self.assertEqual(t.reserved_elixir, 4)                   # still kept aside, the game has not taken it
        self.assertEqual(self.slots(t, self.raw(8.0, hand, [shot, hog, mine])), [0])

    def test_rootless_hero_shot_proves_nothing(self):
        t = B.PendingActionTracker(owner=0)
        t.register(owner=0, hand_slot=0, card_id=26000014, cost=4, col=3, row=20, tick=100, pre_elixir=8.0,
                   pre_object_ids=frozenset(), now=0)
        shot = {"owner": 0, "nativeObjectId": 5, "cardId": 203000014, "kind": "spell"}
        unit = {"owner": 0, "nativeObjectId": 6, "cardId": 203000014, "kind": "troop"}
        self.assertEqual(self.slots(t, self.raw(8.0, [(0, 26000014)], [shot])), [])
        self.assertEqual(self.slots(t, self.raw(8.0, [(0, 26000014)], [shot, unit])), [0])

    def test_fireball_is_not_the_cannon(self):
        for spell_land in ({"landTick": 120}, {}):
            t = B.PendingActionTracker(owner=0)
            for slot, cost, card, tick in ((0, 4, 28000000, 100), (1, 3, 27000000, 106)):
                t.register(owner=0, hand_slot=slot, card_id=card, cost=cost, col=3, row=20, tick=tick, pre_elixir=9.0,
                           pre_object_ids=frozenset(), now=0)
            ball = {"owner": 0, "nativeObjectId": 5, "cardId": 28000000, "kind": "spell", **spell_land}
            self.assertEqual(self.slots(t, self.raw(5.0, [(0, 28000000), (1, 27000000)], [ball])), [0])
        self.assertTrue(B._same_card(13000096, 27000000))        # an evolved Cannon is a Cannon
        self.assertFalse(B._same_card(13000096, 26000096))

    def test_enemy_hero_is_one_card(self):
        t = B.OpponentDeckTracker(1)
        t.update({"objects": [{"owner": 1, "cardId": c} for c in (203000038, 26000038, 28000000)]})
        self.assertEqual(t.observed, [26000038, 28000000])

    def test_ability_elixir_is_kept_aside(self):
        t = B.PendingActionTracker(owner=0)
        t.spend_ability(2.0, 5.0, now=0)
        self.assertEqual(t.reserved_elixir, 2.0)
        t.reconcile(self.raw(5.0, []), now=.1)
        self.assertEqual(t.reserved_elixir, 2.0)
        t.reconcile(self.raw(3.05, []), now=.2)          # the game has taken it
        self.assertEqual(t.reserved_elixir, 0)


class AbilityElixirTest(unittest.TestCase):
    def test_an_ability_does_not_confirm_the_next_card(self):
        t = B.PendingActionTracker(owner=0)
        t.spend_ability(3.0, 6.0, now=0)
        t.register(owner=0, hand_slot=0, card_id=26000030, cost=1, col=3, row=20, tick=100, pre_elixir=6.3,
                   pre_object_ids=frozenset(), now=.3)
        raw = lambda elixir: {"players": [{"owner": 0, "elixir": elixir, "hand": [{"handIndex": 0, "cardId": 26000030}]},
                                          {"owner": 1}], "objects": []}
        self.assertEqual(t.reconcile(raw(3.9), now=1.5), [])      # the ability's price, 1.5 s after its tap
        self.assertEqual(len(t.reconcile(raw(2.9), now=1.7)), 1)


class SlowTouchTest(unittest.TestCase):
    def test_a_card_on_its_way_is_not_given_up(self):
        for commands, left in (([{"owner": 0, "kind": "play", "tapTick": 130, "cardId": 27000000}], 1), ([], 0),
                               ([{"owner": 0, "kind": "play", "tapTick": 130, "cardId": 28000000}], 0)):
            t = B.PendingActionTracker(owner=0)
            t.register(owner=0, hand_slot=0, card_id=27000000, cost=3, col=3, row=20, tick=100, pre_elixir=6.0,
                       pre_object_ids=frozenset(), now=0)
            raw = {"players": [{"owner": 0, "elixir": 7.0, "hand": [{"handIndex": 0, "cardId": 27000000}]}, {"owner": 1}],
                   "objects": [], "commands": commands}
            t.reconcile(raw, now=2.5)
            self.assertEqual((len(t.pending), t.expired_count), (left, 1 - left))
            t.reconcile(raw, now=5.0)
            self.assertEqual(len(t.pending), 0)                  # never kept forever


class JoinedLateTest(unittest.TestCase):
    def test_a_battle_joined_late_keeps_our_side(self):
        raw = {"players": [{"owner": 1, "hand": [{}]}, {"owner": 0, "hand": [{}]}]}
        with mock.patch.object(B, "_known_accounts", return_value=set()):
            self.assertEqual(B._choose_owner(raw), (1, B.UNSURE_SIDE))         # then checked on screen


class KeptLogTest(unittest.TestCase):
    def test_the_log_goes_on_after_an_interruption(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "decisions.jsonl"
            for n, append in ((1, False), (2, True)):
                with B.RotatingJsonlWriter(p, append=append) as log:
                    log.write_record({"tick": n})
            self.assertEqual(p.read_text("utf-8").count("tick"), 2)


class CrownsTest(unittest.TestCase):
    def test_by_side(self):
        raw = {"crownsRaw": [3, 0], "players": [{"owner": 1, "crownsRaw": 3}, {"owner": 0, "crownsRaw": 0}]}
        for _ in range(2):
            B._crowns_by_owner(raw)
            self.assertEqual(raw["crownsRaw"], [0, 3])
        rootless = {"crownsRaw": [1, 2], "players": [{"owner": 1}, {"owner": 0}]}
        B._crowns_by_owner(rootless)
        self.assertEqual(rootless["crownsRaw"], [1, 2])

    def test_history(self):
        self.assertEqual(A._my_crowns([0, 3], 1, {}), [3, 0])                                   # old ADB result
        self.assertEqual(A._my_crowns([3, 0], 1, {"crowns_order": "mine_first"}), [3, 0])
        self.assertEqual(A._my_crowns([3, 0], 1, {"attestation_digest": "rootless:1:2"}), [3, 0])


class AbilityTest(unittest.TestCase):
    def test_golemsmash_uses_the_row_it_was_shown(self):
        from golemsmash_adapter import GolemSmashSession as G
        me = NS(ability_runtime_states=(NS(source_entity=50), NS(source_entity=20)))
        self.assertEqual(G._ability_rows(me), [50, 20])          # the mask is sorted: (20, 50)


class AdbTest(unittest.TestCase):
    def touch(self, code):
        t = B.Touch("adb", "s", B.Geometry(), dry_run=True)
        t.dry_run, t.ADB_TIMEOUT_S = False, 0.5
        real = subprocess.Popen

        def popen(cmd, **kw):
            return real([sys.executable, "-u", "-c", code], **kw)
        return t, mock.patch.object(B.subprocess, "Popen", popen)

    def test_frozen_adb_loses_the_gesture_once(self):
        t, patch = self.touch("import time; time.sleep(30)")
        with patch, mock.patch.object(B.subprocess, "run") as again:
            t0 = time.monotonic()
            self.assertTrue(t.play(0, 1, 3, 20, use_swipe=False)["failed"])
            self.assertLess(time.monotonic() - t0, 5)
            again.assert_not_called()                            # perhaps made: never replayed
            for _ in range(2):
                t.play(0, 1, 3, 20, use_swipe=False)
            with self.assertRaises(B.AdbLost):
                t.play(0, 1, 3, 20, use_swipe=False)

    def test_dead_adb(self):
        t, patch = self.touch("pass")
        with patch, mock.patch.object(B.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "adb")):
            self.assertTrue(t.play(0, 1, 3, 20, use_swipe=False)["failed"])

    def test_answering_adb(self):
        t, patch = self.touch("import sys\nfor l in sys.stdin: print(l.split('echo ')[-1], end='')")
        t.ADB_TIMEOUT_S = 10                                     # a busy PC is slow to start the program that answers
        with patch:
            self.assertNotIn("failed", t.play(0, 1, 3, 20, use_swipe=False))
        t._close_shell()


class StopTest(unittest.TestCase):
    def test_bridge_quits_when_the_app_disappears(self):
        code = "import light_bridge as B, time; B._watch_stop_requests(); print('up', flush=True); time.sleep(30)"
        env = {**os.environ, "LIGHT_STOP_PIPE": "1", "PYTHONPATH": str(HERE.parent)}
        p = subprocess.Popen([sys.executable, "-B", "-c", code], cwd=HERE, env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "up")
        p.stdin.close()
        self.assertEqual(p.wait(5), 0)
        p.stdout.close()


class RootlessTest(unittest.TestCase):
    def probe(self):
        p = _probe(mock.Mock(own=0))
        p._state_addr = "0x1"
        return p

    def test_one_failed_read_keeps_the_battle(self):
        p = self.probe()
        p._reader.command.side_effect = OSError("page moved")
        for _ in range(rp.READ_FAILS_MAX - 1):
            with self.assertRaises(Exception):
                p.observe()
        self.assertEqual(p._state_addr, "0x1")
        with self.assertRaises(Exception):
            p.observe()
        self.assertIsNone(p._state_addr)

    def test_side_is_put_back(self):
        p = self.probe()
        p._convert_state = lambda st: {"players": [{"deck": [], "hand": []}, {}], "ended": False}
        with self.assertRaises(Exception):
            p.observe()
        self.assertEqual(p._reader.own, 0)

    def test_slow_search_gets_more_time(self):
        p = _probe(mock.Mock(own=0))
        p._reader.discover.return_value = {}
        p._ensure_state_addr()
        self.assertGreater(p._reader.discover.call_args.kwargs["deadline"], time.monotonic() + 60)

    def test_kinds_and_costs(self):
        self.assertEqual(rp._infer_kind("Cannon", 5000010, True, 27000000), "building")
        self.assertEqual(rp._infer_kind("Knight", 5000010, True, 26000000), "troop")
        self.assertEqual(rp._infer_kind("PoisonArea", 3000010, False, -1), "spell")
        self.assertEqual(rp._card_cost(26000108), 7)
        self.assertTrue(all(rp._infer_kind(n, 1, hp, c) in {*B.KIND_TO_ENTITY, "tower-king", "tower-princess"}
                            for n in ("Zap", "PoisonArea", "KingTower") for hp in (0, 1) for c in (-1, 28000008)))


class SideTest(unittest.TestCase):
    def test_both_accounts_known(self):
        self.assertEqual(B.SideSwitch(1).owner, 1)
        self.assertIsInstance(B.SideSwitch(1), B.BridgeError)


class AppFixesTest(unittest.TestCase):
    def ready(self, **cfg):
        a = app(rootless=True, **cfg)
        a._busy_probe = a._prepare_now = False
        a._session_no = a._run_games = a._run_losses = 0
        a._rootless_on = lambda: True
        return a

    def test_play_while_the_last_session_ends(self):
        a, procs, hold, ending = self.ready(), [], threading.Event(), threading.Event()

        class Proc:
            def __init__(self, *_, **__):
                self.end, self.stdout = threading.Event(), self
                procs.append(self)
            def __iter__(self): self.end.wait(5); return iter(())
            def poll(self): return 0 if self.end.is_set() else None
            def wait(self, *_): return 0

        def log(text, *_):
            if text.startswith("AI exited") and not ending.is_set():
                ending.set()
                hold.wait(5)
        a._log = log
        stopped = []
        a._end_bridge = stopped.append
        with mock.patch.object(A.subprocess, "Popen", Proc):
            a.start_ai(); time.sleep(.2)
            procs[0].end.set(); ending.wait(2)
            self.assertTrue(a.start_ai()["ok"]); time.sleep(.2)
            hold.set(); time.sleep(.2)
            self.assertTrue(a._running())
            a.stop_ai(); time.sleep(.1)
            self.assertEqual(stopped, [procs[1]])
            procs[1].end.set(); time.sleep(.1)
        self.assertFalse(a._running())

    def test_first_play_leaves_the_old_history_alone(self):
        a, tagged = self.ready(), []
        a._tag_new_runs = lambda: tagged.append(a._session_no)
        a._run_session = lambda *_: None
        a.start_ai()
        self.assertEqual(tagged, [])

    def test_no_play_while_preparing(self):
        a = self.ready()
        a._busy_probe = True
        self.assertFalse(a.start_ai()["ok"])

    def test_interrupted_match_is_not_live(self):
        a = self.ready()
        a._live, a._in_match = {"x": 1}, True
        a._handle_line("MATCH 2/10 interrupted: lost")
        self.assertIsNone(a._live)
        self.assertFalse(a._in_match)
        a._handle_line("MATCH 4/10")
        self.assertEqual(a._run_games, 3)

    def test_import_never_replaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp, "a", "m.pt"), Path(tmp, "b", "m.pt")
            for p, text in ((src, "new"), (dst, "old")):
                p.parent.mkdir()
                p.write_text(text)
            self.assertEqual(A._free_model_path(src, dst).name, "m (2).pt")
            dst.write_text("new")
            self.assertEqual(A._free_model_path(src, dst), dst)      # the same model

    def test_overlay_environment(self):
        with mock.patch.dict(os.environ, {"TCL_LIBRARY": "x", "TK_LIBRARY": "y"}):
            self.assertFalse({"TCL_LIBRARY", "TK_LIBRARY"} & set(A._child_env()))


class SummaryPlays(unittest.TestCase):
    def test_confirmed_plays_come_from_the_result(self):
        import json, tempfile
        from pathlib import Path
        import battle_summary
        with tempfile.TemporaryDirectory() as d:
            row = {"tick": 1, "t": 1.0, "elixir": 5.0, "actions": [
                {"kind": "ActionKind.PLAY_CARD", "touches": {"mode": "ipc_human", "confirmed": "pending"}}]}
            (Path(d) / "decisions.jsonl").write_text(json.dumps(row) + "\n", "utf-8")
            (Path(d) / "result.json").write_text(json.dumps({"won": True, "confirmed_plays": 1, "failed_plays": 0}), "utf-8")
            battle_summary.write_summary(Path(d))
            got = json.loads((Path(d) / "summary.json").read_text("utf-8"))["plays"]
        self.assertEqual((got["total"], got["confirmed"], got["failed"], got["confirm_rate_pct"]), (1, 1, 0, 100.0))


class OpponentPlaysTest(unittest.TestCase):
    """The recording notes the opponent's cards from the board, once landed."""

    def unit(self, uid, name, card, owner=0, kind="troop", deploying=True, **more):
        return {"nativeObjectId": uid, "name": name, "cardId": card, "owner": owner, "kind": kind, "x": 5000, "y": 9000,
                "deploying": deploying, "deployTimeMs": 1000, "deployRemainingMs": 950 if deploying else None, **more}

    def record(self, frames, side=1):
        import recordings
        from tick_recorder import TickRecorder
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.db"
            rec = TickRecorder(path)
            for tick, objects, commands in frames:
                rec.add({"ok": True, "tick": tick, "players": [], "objects": objects, "commands": commands})
            mid = rec.finish(game="cr", arena=None, recorded_side=side, recorded_by="ai:x", winner=1)
            db = recordings.open_db(path)
            try:
                self.again = recordings.complete(db, mid)
                return recordings.plays(db, mid)
            finally:
                db.close()

    def test_plays(self):
        fireball = self.unit(20, "FireballSpell", 28000000, kind="spell", deploying=False,
                             projectile={"destinationX": 12500, "destinationY": 24500})
        rows = self.record([
            (100, [self.unit(1, "Knight", 26000000, deploying=False)], []),       # there before: unknown time
            (200, [self.unit(2, "Skeleton", 26000010), self.unit(3, "Skeleton", 26000010)], []),
            (300, [fireball], []),
            (400, [self.unit(4, "ArcherQueen_EV1", 13000069)], []),
            (500, [self.unit(5, "MusketeerTurret", 203000014)], []),              # an ability
            (600, [self.unit(6, "HogRider", 26000021, owner=1)], []),             # ours: from the taps only
        ])
        self.assertEqual([(r["card_name"], r["side"], r["land_tick"], r["source"]) for r in rows],
                         [("Skeletons", 0, 199, "board"), ("Fireball", 0, 300, "board"), ("ArcherQueen", 0, 399, "board")])
        self.assertEqual((rows[1]["x"], rows[1]["y"]), (12500, 24500))
        self.assertEqual(self.again, 0)

    def test_taps_are_kept_alone(self):
        tap = {"kind": "play", "owner": 0, "tapTick": 180, "cardId": 26000010, "x": 5000, "y": 9000, "playNumber": 1}
        rows = self.record([(190, [], [tap]), (200, [self.unit(2, "Skeleton", 26000010)], [])])
        self.assertEqual([(r["tap_tick"], r["source"]) for r in rows], [(180, "tap")])


if __name__ == "__main__":
    unittest.main()
