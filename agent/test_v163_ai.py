"""v1.6.3: what the AI counts of the enemy, settings changed during a session, battles where no card lands."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import cpu_threads
import light_bridge as B
import name_maps as N
import session_rules as SR
from enemy_extras import EnemyExtras, EnemyPlays


class EnemyCardsTest(unittest.TestCase):
    def test_only_what_the_card_puts_down(self):
        own = N.is_card_own_object
        for card, unit, kind in (("Witch", "Witch", "troop"), ("Witch", "Witch_EV1", "troop"), ("Knight", "KnightHero", "troop"),
                                 ("GoblinCage", "GoblinCage_EV1_TEMPNAME", "building"), ("ElixirGolem", "ElixirGolem1", "troop"),
                                 ("ElectroDragon", "electro_dragon_ev1", "troop"), ("Zap", "Zap", "spell"),
                                 ("BarbarianKing", "BarbarianKing", "troop")):
            self.assertTrue(own(card, unit, kind), (card, unit))
        for card, unit, kind in (("Witch", "WitchProjectile", "projectile"), ("Golem", "Golemite", "troop"),
                                 ("ElixirGolem", "ElixirGolem2", "troop"), ("GoblinDrill", "Goblin", "troop"),
                                 ("Wallbreakers", "Wallbreaker_mini", "troop"), ("Musketeer", "MusketeerTurret", "building"),
                                 ("BarbLog", "BarbLogHeroProjectileReRolling", "spell")):
            self.assertFalse(own(card, unit, kind), (card, unit))

    def test_evolved_and_hero_cards_have_a_name(self):
        for cid, name in ((13000007, "Witch"), (203000000, "Knight"), (26000007, "Witch"), (26000108, "BarbarianKing")):
            self.assertEqual(N.entity_card_name(types.SimpleNamespace(card_id=cid)), name)

    def test_same_play_and_mirror(self):
        p = EnemyPlays()
        self.assertEqual(p.judge("RoyalHogs", 1000, 15), "play")
        self.assertIsNone(p.judge("RoyalHogs", 1000, 15))              # the other hogs
        self.assertIsNone(p.judge("RoyalHogs", 1040, 15))              # too soon to be played again
        self.assertEqual(p.judge("RoyalHogs", 1420, 13), "mirror")
        self.assertIsNone(p.judge("RoyalHogs", 1420, 13))
        for i, c in enumerate(("Witch", "Arrows", "Knight", "Zap")):
            self.assertEqual(p.judge(c, 1500 + 40 * i, 15), "play")
        self.assertEqual(p.judge("RoyalHogs", 1700, 15), "play")

    def test_abilities_collector_and_zap(self):
        x = EnemyExtras(0)
        unit = {"nativeObjectId": 5, "owner": 1, "name": "MusketeerHero"}
        self.assertEqual(x.update({"objects": [unit], "abilityTimers": [{"owner": 1, "remainingCharges": 1, "objectIds": [5]}]}, 100), (0.0, 0))
        used = {"objects": [unit], "abilityTimers": [{"owner": 1, "remainingCharges": 0, "objectIds": [5]}]}
        self.assertEqual([x.update(used, 105)[0], x.update(used, 110)[0]], [3.0, 0.0])
        pump = {"objects": [{"nativeObjectId": 9, "owner": 1, "name": "ElixirCollector", "landTick": 200}]}
        self.assertEqual([x.update(pump, t)[1] for t in (205, 515, 525, 820)], [0, 0, 1, 1])
        self.assertEqual(x.update({"objects": []}, 830)[1], 1)          # it gives one more when it goes away
        tap = {"kind": "play", "owner": 1, "tapTick": 1000, "playNumber": 3, "commandCardId": 28000008}
        x.update({"commands": [tap]}, 1018)
        self.assertEqual(x.instant_spells, [])
        x.update({"commands": []}, 1023)                               # no longer listed: it has landed
        self.assertEqual(x.instant_spells, ["Zap"])
        x.update({"commands": []}, 1028)
        self.assertEqual(x.instant_spells, [])
        x.update({"commands": [dict(tap, owner=0, tapTick=1100)]}, 1125)
        self.assertEqual(x.instant_spells, [])                         # our own

    def test_an_ability_seen_by_what_it_puts_on_the_board(self):
        prince = {"nativeObjectId": 5, "owner": 1, "name": "LittlePrince"}
        guard = {"nativeObjectId": 6, "owner": 1, "name": "DummySpawnLittlePrinceGuard"}
        x = EnemyExtras(0)
        x.update({"objects": [prince]}, 100)
        self.assertEqual(x.update({"objects": [guard]}, 105)[0], 3.0)                 # he died while casting
        self.assertEqual(x.update({"objects": [guard, dict(guard, nativeObjectId=7)]}, 110)[0], 0.0)
        x.reset()
        timer = {"owner": 1, "remainingCharges": 0, "objectIds": [5]}
        self.assertEqual(x.update({"objects": [prince], "abilityTimers": [timer]}, 100)[0], 3.0)
        self.assertEqual(x.update({"objects": [prince, guard]}, 105)[0], 0.0)         # already counted
        self.assertEqual(x.update({"objects": [dict(guard, nativeObjectId=9)]}, 400)[0], 0.0)      # nobody made it

    def test_joining_a_battle_under_way(self):
        timer = {"owner": 1, "remainingCharges": 0, "objectIds": [5]}
        frame = {"objects": [{"nativeObjectId": 5, "owner": 1, "name": "LittlePrince"}], "abilityTimers": [timer]}
        x = EnemyExtras(0)
        self.assertEqual([x.update(frame, 900)[0], x.update(frame, 905)[0]], [0.0, 0.0])          # used before we came
        self.assertEqual(self.counted(26000018, 700, late=True), [("MiniPekka", 0)])       # seen, not paid now
        self.assertEqual(self.counted(26000018, 100, late=True), [("MiniPekka", 4)])       # start of the battle

    def test_barbarian_king_is_not_paid_as_a_skeleton_king(self):
        self.assertEqual(self.counted(26000069, 700, 2306196429), [7.0])
        self.assertEqual(self.counted(26000069, 700), [("SkeletonKing", 4)])

    @staticmethod
    def counted(card, tick, gid=None, late=False):
        """What cr-rl counts for one enemy unit that appears."""
        import cr_rl_adapter as C
        s = C.CrRlSession.__new__(C.CrRlSession)
        s.owner, s.raw, s.uvoc, s.seen_opp_oids, s.opp_plays, s.king_fired, got = 0, {}, {}, set(), EnemyPlays(), [False, False], []
        s._joined_late = None if late else False
        s.opp_tracker = types.SimpleNamespace(on_play=lambda c, _f, _t, cost: got.append((c, cost)), on_ability=lambda _t, cost: got.append(cost))
        unit = types.SimpleNamespace(entity_id=5, owner=1, entity_kind="troop", card_id=card, native_data_global_id=gid,
                                     position=(9000, 9000), velocity=(0, 0), hitpoints=10, max_hitpoints=10)
        s._build_units(types.SimpleNamespace(tick=tick, towers=(), entities=[unit]), {})
        return got


class PaceTest(unittest.TestCase):
    def told(self, speed_at):
        pace, tick, told = B.GamePace(), 100.0, []
        for i in range(800):                                           # one look every 0.25 s
            tick += 5 * speed_at(i)
            told.append(pace.add(int(tick), 1000 + i * .25))
        return sum(told)

    def test_a_slow_mumu_is_told_once(self):
        self.assertEqual(self.told(lambda i: 1), 0)
        self.assertEqual(self.told(lambda i: 0.2 if i in (300, 301) else 1), 0)           # one stall is nothing
        self.assertEqual(self.told(lambda i: 0.2 if i % 25 < 2 else 1), 1)
        self.assertEqual(self.told(lambda i: 0.6), 1)


class StopRulesTest(unittest.TestCase):
    """The rules must fire on time even when the end screen cannot be read."""

    def after(self, s, won, read=(None, "???"), **res):
        auto = mock.Mock()
        auto._screen_kind.return_value, auto._friendly_result.return_value = "result", False
        auto._screen.return_value = (2, 2, bytes(16))
        with mock.patch.object(SR, "read_result_delta", return_value=read) as ocr, mock.patch.object(B.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            if res:
                s.sync(res.get("trophies_start"))
            return B._rating_after_match(s, auto, won, res), ocr.called

    @staticmethod
    def road(mine, enemy):
        return {"battle_mode": "Trophy Road", "trophies_start": mine, "trophies_enemy": enemy}

    def test_the_trophies_of_a_battle(self):
        for mine, enemy, won, change in ((10030, 10051, True, 31), (10061, 10087, True, 32), (10153, 10111, False, -33),
                                         (10183, 10156, False, -32), (10120, 10100, True, 28), (10148, 10120, True, 27)):
            self.assertEqual(SR.trophy_change(mine, enemy, won), change)
        self.assertIsNone(SR.trophy_change(None, 5000, True))
        self.assertIsNone(SR.trophy_change(9854, 8891, True))

    def test_a_drop_fires_without_any_reading(self):
        s = SR.SessionRating(SR.RuleConfig(down=60))
        self.assertEqual(self.after(s, False, **self.road(9800, 9800)), (None, True))
        self.assertIn("dropped 61", self.after(s, False, **self.road(9770, 9750))[0])
        s = SR.SessionRating(SR.RuleConfig(down=60))              # Null's Royale: nothing known, nothing read
        self.assertIsNone(self.after(s, False)[0])
        self.assertIn("dropped 60", self.after(s, False)[0])

    def test_a_win_needs_no_screen(self):
        s = SR.SessionRating(SR.RuleConfig(up=60))
        self.assertEqual(self.after(s, True, **self.road(9800, 9800)), (None, False))
        self.assertIn("up +60", self.after(s, True, **self.road(9830, 9830))[0])

    def test_the_gate_takes_less(self):
        s = SR.SessionRating(SR.RuleConfig(down=60))
        self.after(s, False, (-7, "-7"), **self.road(10007, 10034))
        self.assertEqual(s.tracker.net, -7)
        s = SR.SessionRating(SR.RuleConfig(down=60))
        self.after(s, False, (-99, "-99"), **self.road(10007, 10007))      # a badly read number never beats the count
        self.assertEqual(s.tracker.net, -30)

    def test_the_current_number_comes_from_the_game(self):
        rc = SR.RuleConfig(floor_on=True, target=9850)
        self.assertTrue(rc.active)
        s = SR.SessionRating(rc)
        self.assertIsNone(self.after(s, True, **self.road(9800, 9800))[0])
        self.assertEqual(s.rc.current, 9830)
        self.assertIn("reached 9860", self.after(s, True, **self.road(9830, 9830))[0])
        self.assertFalse(SR.RuleConfig(ladder="medals", floor_on=True, target=50).active)

    def test_other_modes_change_nothing(self):
        for mode in ("Challenge", "Friendly Battle", "Training Camp"):
            s = SR.SessionRating(SR.RuleConfig(down=20, floor_on=True, current=5000, floor=4000))
            self.assertEqual(self.after(s, False, (-30, "-30"), battle_mode=mode), (None, False))
            self.assertEqual((s.tracker.net, s.tracker.unread), (0, 0))

    def test_the_mode_of_the_battle(self):
        def refs(name):
            return [{"root": "world", "off": 0x1B0, "sub": 0x18, "name": name, "gid": 72000006}]
        self.assertEqual(B.battle_mode("Arena_L10", refs("Ladder")), "Trophy Road")
        self.assertEqual(B.battle_mode("Arena_Legendary", refs("Challenge_AllCards_EventDeck_NoSet")), "Challenge")
        self.assertEqual(B.battle_mode("Arena_L10", refs("Friendly")), "Friendly Battle")
        self.assertIsNone(B.battle_mode(None, None))


class RoomForTheGameTest(unittest.TestCase):
    def test_pytorch_models_get_the_fastest_setting(self):
        import torch
        before = torch.get_num_threads()
        self.addCleanup(torch.set_num_threads, before)
        self.assertEqual(os.environ.get("KMP_BLOCKTIME"), "0")
        kinds = {"buttercup_adapter": ("is_buttercup_checkpoint", "load_buttercup_checkpoint"),
                 "planc_adapter": ("is_planc_checkpoint", "load_planc"), "cr_rl_adapter": ("is_cr_rl_checkpoint", "load_cr_rl_checkpoint")}
        for kind in (*kinds, "v4"):
            torch.set_num_threads(1)
            with contextlib.ExitStack() as stack:
                for module, (check, load) in kinds.items():
                    stack.enter_context(mock.patch(f"{module}.{check}", return_value=module == kind))
                    stack.enter_context(mock.patch(f"{module}.{load}", return_value=kind))
                stack.enter_context(mock.patch("native_runner.training.v4.policy_session.load_policy_v4", return_value=kind))
                self.assertEqual(B._load_model_raw(__file__, "cpu"), kind)
            self.assertEqual(torch.get_num_threads(), cpu_threads.count(), kind)

    def test_the_number_of_threads_follows_the_processor(self):
        for cores, expected in ((None, 1), (1, 1), (2, 1), (4, 2), (8, 4), (12, 4), (32, 4)):
            with mock.patch("os.cpu_count", return_value=cores):
                self.assertEqual(cpu_threads.count(), expected, cores)


class TouchTest(unittest.TestCase):
    def touch(self):
        t = object.__new__(B.Touch)
        t.dry_run, t._human, t._fast = False, object(), mock.Mock(human_ready=True)
        t._start_fast_tap = mock.Mock(return_value="plain")
        return t

    def test_no_card_lands(self):
        t = self.touch()
        first = t._fast
        for confirmed, lost in ((0, 1), (0, 2), (5, 3)):
            t.note_results(confirmed, lost)
        self.assertIs(t._fast, first)                                  # some lost cards are normal
        t.note_results(0, 3)
        first.close.assert_called_once()
        self.assertEqual((t._human, t._fast), (None, "plain"))
        t.note_results(0, 9)
        self.assertEqual(t._start_fast_tap.call_count, 1)


class PendingTest(unittest.TestCase):
    def frame(self, tick):
        return {"tick": tick, "players": [{"owner": 0, "elixir": 8.0, "hand": [{"handIndex": i, "cardId": 26000000 + i} for i in range(4)]}],
                "objects": []}

    def test_a_lag_is_not_a_lost_card(self):
        t = B.PendingActionTracker(owner=0)
        t.register(owner=0, hand_slot=1, card_id=26000001, cost=3, col=5, row=5, tick=100, pre_elixir=8.0, pre_object_ids=frozenset(), now=0.0)
        t.reconcile(self.frame(110), now=3.0)                          # 3 s on the PC, half a second in the game
        self.assertEqual((len(t.pending), t.expired_count), (1, 0))
        t.reconcile(self.frame(150), now=3.5)
        self.assertEqual((len(t.pending), t.expired_count), (0, 1))
        t.register(owner=0, hand_slot=1, card_id=26000001, cost=3, col=5, row=5, tick=150, pre_elixir=8.0, pre_object_ids=frozenset(), now=4.0)
        t.reconcile(self.frame(150), now=9.5)                          # a game that is stuck does not keep it for ever
        self.assertEqual(t.expired_count, 2)


class LiveSettingsTest(unittest.TestCase):
    def setUp(self):
        self.args = types.SimpleNamespace(auto_ui=True, loop_matches=10, no_record=False)
        self.auto = types.SimpleNamespace(gem_limit=50, loss_limit=3)
        p = mock.patch.dict(B._LIVE, args=self.args, automator=self.auto, rating=None)
        p.start()
        self.addCleanup(p.stop)

    def test_all_of_them(self):
        B._apply_live_settings({"gem_limit": 0, "autoplay": False, "matches": 3, "stop3": False, "record_replays": False})
        self.assertEqual((self.auto.gem_limit, self.auto.loss_limit), (0, 0))
        self.assertEqual((self.args.auto_ui, self.args.loop_matches, self.args.no_record), (False, 3, True))
        B._apply_live_settings({"gem_limit": "9", "autoplay": 1, "matches": None})       # not the right type: nothing
        self.assertEqual((self.auto.gem_limit, self.args.auto_ui, self.args.loop_matches), (0, False, 3))

    def test_through_the_input_of_the_bridge(self):
        lines = io.StringIO('set {"gem_limit":7}\nset nonsense\nfinish on\n')
        done = B.threading.Event() if hasattr(B, "threading") else __import__("threading").Event()
        with mock.patch.dict(B.os.environ, LIGHT_STOP_PIPE="1"), mock.patch.object(B.sys, "stdin", lines), \
                mock.patch.object(B.os, "_exit", side_effect=lambda c: done.set()), mock.patch.dict(B._FINISH):
            B._watch_stop_requests()
            self.assertTrue(done.wait(10))
            self.assertTrue(B._FINISH["asked"])
        self.assertEqual(self.auto.gem_limit, 7)

    def test_stop_rules_keep_the_count(self):
        cfg = {"ladder": "trophies", "drop_from": "start", "floor_on": True, "tr_cur": 5000, "tr_floor": 4900, "tr_down": 90}
        B._apply_live_settings(cfg)
        r = B._LIVE["rating"]
        self.assertIsNone(r.apply(-30))
        B._apply_live_settings(dict(cfg, tr_down=50, tr_floor=0))
        self.assertIs(B._LIVE["rating"], r)
        self.assertEqual((r.tracker.net, r.rc.current, r.rc.down), (-30, 4970, 50))
        self.assertIsNotNone(r.apply(-30))
        B._apply_live_settings(dict(cfg, tr_cur=6000, tr_down=500, tr_floor=0))          # the player typed a new number
        self.assertEqual((r.rc.current, r.tracker.net), (6000, -60))
        r.status(-30)                                                                    # the window now shows 6000
        r.apply(-30)
        r.status(-30)
        B._apply_live_settings(dict(cfg, tr_cur=5970, tr_down=500, tr_floor=0))
        self.assertEqual(r.rc.current, 5970)
        B._apply_live_settings(dict(cfg, tr_cur=6000, tr_down=500, tr_floor=0))          # back to the number of the start
        self.assertEqual(r.rc.current, 6000)
        B._apply_live_settings({"ladder": "trophies"})                                   # every rule off...
        self.assertFalse(B._LIVE["rating"].rc.active)
        B._apply_live_settings({"ladder": "trophies", "tr_down": 100, "drop_from": "start"})
        self.assertEqual(B._LIVE["rating"].tracker.net, -90)                             # ...and on again

    def session(self, said_loading=None, said_waiting=None):
        """run() with a fake game: 4 battles asked; what the player changes at a given moment."""
        log = []

        class Auto(B.MatchAutomator):
            def _in_battle(self): return False
            def _screen_kind(self): return "?"
            def start_next_match(self, **_k): log.append("next"); return True

            def wait_new_battle(self, _t):
                if said_waiting and log.count("next") == 1:
                    B._apply_live_settings(said_waiting)
                return not said_waiting or log.count("next") > 3

        def load(*_a):
            if said_loading:
                self.assertEqual(B._apply_live_settings(said_loading), [])
            return types.SimpleNamespace(checkpoint_sha256="x")
        args = B.parse_args(["--auto-ui", "--loop-matches", "4", "--gem-limit", "50", "--artifact-dir", "unused", "--no-record"])
        gate = types.SimpleNamespace(verify_start=lambda: {"attestation": {}})
        touch = types.SimpleNamespace(gesture_lock=None, _human=None, _ipc_size=None, close=lambda: None)
        from rootless import ipc_touch, rootless_probe
        with mock.patch.dict(B.os.environ, LIGHT_ROOTLESS="1"), mock.patch.dict(B._LIVE, args=None, automator=None, rating=None), \
                mock.patch.object(rootless_probe, "RootlessProbe", lambda **_k: types.SimpleNamespace(instance_index=0)), \
                mock.patch.object(ipc_touch, "IpcTouch", lambda *_a, **_k: touch), mock.patch.object(B, "_STOP_LOCKS", []), \
                mock.patch.multiple(B, Gate=lambda *_a, **_k: gate, _load_model=load, MatchAutomator=Auto, _tee_stdout=lambda _p: None,
                                    _watch_stop_requests=lambda: None, _rating_after_match=lambda *_a: None,
                                    run_single_match=lambda *_a, **_k: log.append("battle") or {"terminated": True, "won": True}):
            B.run(args)
            return log, args, B._LIVE["automator"], B._LIVE["rating"]

    def test_changed_while_the_model_loads(self):
        log, args, auto, rating = self.session({"gem_limit": 0, "autoplay": False, "matches": 1, "ladder": "trophies", "tr_down": 60})
        self.assertEqual((log, args.auto_ui, auto.gem_limit, rating.rc.down), (["battle"], False, 0, 60))
        self.assertEqual(self.session()[0].count("battle"), 4)

    def test_no_new_battle_once_the_settings_say_so(self):
        for change in ({"autoplay": False}, {"matches": 1}):
            self.assertEqual(self.session(None, change)[0], ["battle", "next"], change)
        self.assertEqual(self.session(None, {"matches": 5})[0].count("battle"), 5)

    def test_a_missing_first_count_keeps_the_losses(self):
        r = SR.SessionRating(SR.RuleConfig(down=100, drop_from="start"))
        r.sync(None)
        r.apply(-30)
        r.sync(4970)
        self.assertEqual(r.tracker.net, -30)
        r.sync(4940)
        self.assertEqual(r.tracker.net, -60)



class RecordedPlaysTest(unittest.TestCase):
    """What a recording notes of the enemy when the reader has no enemy taps."""
    @staticmethod
    def frame(tick, *objects):
        return {"tick": tick, "objects": [{"owner": 1, "kind": "troop", "nativeObjectId": i, "x": x, "y": y, **more}
                                          for i, x, y, more in objects]}

    def plays(self, *frames):
        from tick_recorder import BoardPlays
        board = BoardPlays()
        for f in (self.frame(1), *frames):
            board.add(f)
        return [(p["cardId"], p["landTick"], p["x"], p["y"]) for p in board.plays]

    def test_the_miner_is_noted_where_it_comes_out(self):
        m = {"cardId": 26000032, "name": "Miner", "deployTimeMs": 1000}
        self.assertEqual(self.plays(self.frame(100, (7, 9242, 6224, {**m, "deploying": False, "stateRaw": 6})),
                                    self.frame(110, (7, 5000, 14000, {**m, "deploying": False, "stateRaw": 6})),
                                    self.frame(120, (7, 2500, 23500, {**m, "deploying": True, "stateRaw": 4})),
                                    self.frame(150, (7, 2600, 23900, {**m, "deploying": False, "stateRaw": 1}))),
                         [(26000032, 100, 2500, 23500)])

    def test_evolved_electro_dragon_and_the_goblin_of_a_cage(self):
        u = {"deployTimeMs": 1000, "deploying": True}
        got = self.plays(self.frame(100, (7, 1, 2, {**u, "cardId": 26000063, "name": "electro_dragon_ev1"})),
                         self.frame(200, (8, 1, 2, {**u, "cardId": 27000012, "name": "GoblinCage_EV1_GoblinBrawler"})))
        self.assertEqual([c for c, *_ in got], [26000063])

    def test_arrows_are_noted_where_they_are_aimed(self):
        a = {"kind": "spell", "cardId": 28000001, "name": "ArrowsSpell"}
        aim = lambda x, y: {**a, "projectile": {"destinationX": x, "destinationY": y}}
        self.assertEqual(self.plays(self.frame(100, (7, 7948, 6487, a), (8, 8000, 6500, aim(3000, 22000)), (9, 8000, 6500, aim(4000, 23000)))),
                         [(28000001, 100, 3500, 22500)])

    def test_a_reader_without_the_unit_details(self):
        got = self.plays(self.frame(155, (7, 1, 2, {"cardId": 26000021, "name": "HogRider", "deploying": False, "landTick": 151})),
                         self.frame(200, (8, 1, 2, {"kind": "spell", "cardId": 203000000, "name": "KnightHero", "landTick": 196})),
                         self.frame(295),
                         self.frame(300, (9, 1, 2, {"cardId": 26000014, "name": "Musketeer", "deploying": False, "landTick": -1})))
        self.assertEqual([c for c, *_ in got], [26000021, 26000000])


if __name__ == "__main__":
    unittest.main()
