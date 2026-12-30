"""Tests for Light AI v1.5.0: Check setup, stop rules on trophies, emotes and the bridge fix pack."""
from __future__ import annotations

import io
import json
import random
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import emotes as EM
import light_app as A
import light_bridge as B
import session_rules as SR
import setup_check as SC


# ----------------------------------------------------------------------------- stop rules
class RulesTest(unittest.TestCase):
    def words(self, *texts, y=1500):
        return [{"t": t, "x": 100 + 60 * i, "y": y, "w": 50, "h": 30} for i, t in enumerate(texts)]

    def test_delta_must_match_the_result(self):
        self.assertEqual(SR.pick_delta(self.words("+30"), 2000, True), 30)
        self.assertIsNone(SR.pick_delta(self.words("+30"), 2000, False))       # a loss never reads as a win
        self.assertEqual(SR.pick_delta(self.words("-", "29"), 2000, False), -29)
        self.assertIsNone(SR.pick_delta(self.words("+30", "+12"), 2000, True))  # two numbers: unsure
        self.assertIsNone(SR.pick_delta(self.words("+30"), 2000, None))

    def test_drop_from_peak_and_from_start(self):
        rc = SR.RuleConfig(down=50)
        s = SR.SessionRating(rc)
        self.assertIsNone(s.apply(30))
        self.assertIsNone(s.apply(30))                 # +60, best +60
        self.assertIsNone(s.apply(-29))                # drop 29 from the best
        self.assertIn("dropped 58", s.apply(-29))      # drop 58 >= 50, though the session is still +2
        rc2 = SR.RuleConfig(down=50, drop_from="start")
        s2 = SR.SessionRating(rc2)
        for d in (30, 30, -29, -29):
            self.assertIsNone(s2.apply(d))             # net +2: no loss since PLAY

    def test_up_floor_and_target(self):
        self.assertIn("up +60", SR.SessionRating(SR.RuleConfig(up=50)).apply(60))
        s = SR.SessionRating(SR.RuleConfig(floor_on=True, current=5030, floor=5000))
        self.assertIsNone(s.apply(-10))                            # 5020: one more -10 loss stays above
        self.assertIn("floor protection", s.apply(-15))           # 5005 - 15 (last loss) < 5000
        self.assertEqual(s.rc.current, 5005)
        t = SR.SessionRating(SR.RuleConfig(floor_on=True, current=5960, target=6000))
        self.assertIsNone(t.apply(30))
        self.assertIn("reached 6020", t.apply(30))

    def test_floor_needs_the_current_number(self):
        rc = SR.RuleConfig(floor_on=True, floor=5000, down=100)          # "Current" left empty
        s = SR.SessionRating(rc)
        self.assertIsNone(s.apply(30))                                   # it used to stop after the first win
        self.assertEqual((s.rc.current, s.status(30)["track_current"]), (0, False))
        self.assertFalse(SR.RuleConfig(ladder="medals", floor_on=True, floor=5000).active)      # trophies are given by the game
        self.assertIn("floor", SR.SessionRating(SR.RuleConfig(floor_on=True, floor=5000, current=5010)).start_reason())
        self.assertIsNone(SR.SessionRating(SR.RuleConfig(floor_on=True, floor=5000, current=5100)).start_reason())
        steps = SR.SessionRating(SR.RuleConfig(ladder="steps", floor_on=True, target=2))    # steps start at 0
        self.assertIsNone(steps.apply(1))
        self.assertIn("reached 2", steps.apply(1))

    def test_the_game_count_puts_an_unread_match_right(self):
        s = SR.SessionRating(SR.RuleConfig(down=50, floor_on=True, current=4000, floor=100))
        s.sync(5000)                                          # match 1: the game knows better than the field
        self.assertIsNone(s.apply(-30))
        s.sync(4970)                                          # match 2: its end screen is not read
        s.sync(4941)                                          # match 3: the game shows that match 2 cost 29
        self.assertEqual((s.tracker.net, s.tracker.drawdown, s.rc.current), (-59, 59, 4941))
        self.assertIn("dropped", s.apply(28) or SR.rating_stop_reason(SR.RuleConfig(down=20), s.tracker))
        m = SR.SessionRating(SR.RuleConfig(ladder="medals", down=50))
        m.sync(5000)
        self.assertIsNone(m.first_start)                      # trophies say nothing about medals

    def test_ocr_survives_an_odd_character(self):
        done = SimpleNamespace(returncode=0, stderr="", stdout='{"w":9,"h":9,"words":[{"t":"\x07v","x":1,"y":1,"w":1,"h":1}]}')
        with mock.patch.object(SR.subprocess, "run", return_value=done):
            self.assertEqual(SR.ocr_words(b"")[1], 9)

    def test_config_round_trip(self):
        cfg = {**A.DEFAULT_CFG, "ladder": "medals", "md_down": 80, "md_cur": 1200, "floor_on": True, "md_floor": 1100}
        rc = SR.RuleConfig.from_cfg(cfg)
        self.assertEqual((rc.ladder, rc.down, rc.current, rc.floor), ("medals", 80, 1200, 1100))
        self.assertTrue(rc.needs_reading)
        back = SR.RuleConfig.from_dict(json.loads(json.dumps(rc.to_dict())))
        self.assertEqual(back, rc)
        self.assertFalse(SR.RuleConfig.from_cfg(A.DEFAULT_CFG).active)                 # all off by default
        self.assertFalse(SR.RuleConfig(ladder="steps", down=3).needs_reading)          # steps: no OCR

    @unittest.skipUnless(shutil.which("powershell"), "Windows OCR needs PowerShell")
    def test_reads_a_drawn_end_screen(self):
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (900, 2000), (34, 52, 92))
        d = ImageDraw.Draw(img)
        font = ImageFont.truetype("arialbd.ttf", 64)
        d.text((260, 420), "+30", fill="white", font=font, stroke_width=4, stroke_fill="black")   # opponent half
        d.text((620, 1130), "+30", fill="white", font=font, stroke_width=4, stroke_fill="black")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        delta, seen = SR.read_result_delta(buf.getvalue(), True)
        self.assertEqual(delta, 30, seen)
        raw = img.convert("RGBA").tobytes()
        self.assertEqual(SR.read_result_delta(SR.rgba_to_png(900, 2000, raw), True)[0], 30)


# ----------------------------------------------------------------------------- emotes
class EmoteTest(unittest.TestCase):
    def state(self, t, **kw):
        base = dict(my_hp={"king": 4000, "left": 2500, "right": 2500}, foe_hp={"king": 4000, "left": 2500, "right": 2500})
        base.update(kw)
        return EM.StepState(t_s=t, **base)

    def match(self, mode, seed):
        eng = EM.EmoteEngine(mode, random.Random(seed))
        sent = []
        t = 0.0
        while t < 180.0:
            crowns = 1 if t > 90 else 0
            key = eng.step(self.state(t, crowns_me=crowns, act_prob=0.5 if int(t) % 3 == 0 else 0.1))
            if key:
                sent.append((t, key))
            t += 0.25
        return eng, sent

    def test_only_polite_emotes_and_paced(self):
        for seed in range(20):
            eng, sent = self.match("nice_medium", seed)
            self.assertTrue(all(k in EM.FRIENDLY for _, k in sent))
            self.assertLessEqual(len(sent), eng.target + 1)
            gaps = [b[0] - a[0] for a, b in zip(sent, sent[1:])]
            self.assertTrue(all(g >= 9.0 for g in gaps), gaps)
            self.assertTrue(all(a[1] != b[1] for a, b in zip(sent, sent[1:])))   # never twice in a row
        for seed in range(20):
            _, sent = self.match("nice_low", seed)
            self.assertTrue(all(k == "goblin_kiss" for _, k in sent))
            self.assertLessEqual(len(sent), 4)

    def test_random_draws_from_the_eight_pictures(self):
        seen, first = set(), set()
        for seed in range(40):
            eng, sent = self.match("random", seed)
            keys = [k for _, k in sent]
            self.assertTrue(set(keys) <= set(EM.PICTURES))
            self.assertLessEqual(len(sent), eng.target + 1)
            self.assertEqual(len(set(keys[:8])), len(keys[:8]))              # all different before one comes back
            self.assertTrue(all(a != b for a, b in zip(keys, keys[1:])))
            seen |= set(keys)
            first |= set(keys[:1])
        self.assertEqual(seen, set(EM.PICTURES))
        self.assertGreaterEqual(len(first), 5)                               # not always the same one to start
        for x, y in (EM.POINTS_900x2000[k] for k in EM.PICTURES):            # inside the pictures, above the hand
            self.assertTrue(160 < x < 780 and 1400 < y < 1650)

    def test_friendly_never_repeats_even_on_a_kiss_only_event(self):
        for seed in range(30):
            eng = EM.EmoteEngine("nice_medium", random.Random(seed))
            eng.sent = [(0.0, "goblin_kiss")]
            self.assertIsNone(eng._pick(EM.RULES["push_damage"][1]))
        self.assertEqual(EM.EmoteEngine("nice_low")._pick({"goblin_kiss": 1}), "goblin_kiss")

    def test_never_while_a_play_is_coming(self):
        eng = EM.EmoteEngine("nice_medium", random.Random(1))
        for t in (1.0, 1.25, 1.5):
            self.assertIsNone(eng.step(self.state(t, act_prob=0.9)))
            self.assertIsNone(eng.step(self.state(t, pending_plays=1)))
            self.assertIsNone(eng.step(self.state(t, threats_near=3)))

    def test_no_mocking_modes(self):
        self.assertEqual(EM.MODE_NAMES, ("off", "nice_low", "nice_medium", "random"))
        with self.assertRaises(ValueError):
            EM.EmoteEngine("cheeky_max")

    def test_tapper_scales_and_sends_on_the_next_step(self):
        taps = []
        touch = SimpleNamespace(geometry=SimpleNamespace(width=1080, height=2400), dry_run=False, last_play=0.0,
                                tap=lambda x, y: taps.append((x, y)))
        clock = iter([10.0, 10.05, 10.3])
        tp = EM.EmoteTapper(touch, (86, 1770), clock=lambda: next(clock))
        self.assertTrue(tp.begin("good_luck"))
        self.assertFalse(tp.begin("wow"))                         # one menu at a time
        slept = []
        self.assertEqual(tp.finish(sleep=slept.append), "good_luck")
        self.assertEqual(taps, [(103, 2124), (320, 2152)])        # 900x2000 points scaled to 1080x2400
        self.assertAlmostEqual(slept[0], EM.MENU_OPEN_S - 0.05)
        self.assertEqual(touch.last_play, 10.3)
        self.assertIsNone(tp.finish())
        self.assertIsNone(EM.parse_button("86;1770"))
        self.assertEqual(EM.parse_button(" 86, 1770 "), (86, 1770))


# ----------------------------------------------------------------------------- check setup
class SetupTest(unittest.TestCase):
    def ask_for(self, answers):
        def ask(serial, command, timeout=8.0):
            for key, out in answers.items():
                if key in command:
                    return 0, out
            return 0, ""
        return ask

    GOOD = {"getprop": "12\n", "wm size": "Physical size: 900x2000\n", "su -c id": "uid=0(root) gid=0(root)\n",
            "dumpsys package": "    versionCode=172612006 minSdk=32\n    versionName=17.456.261206\n",
            "pidof": "4242\n"}

    def test_parsers(self):
        self.assertEqual(SC.parse_size("Physical size: 1080x2400\nOverride size: 2000x900"), "900x2000")
        self.assertEqual(SC.package_version("versionCode=172612006 x\nversionName=17.456.261206"),
                         (172612006, "17.456.261206"))

    def test_adb_all_good(self):
        items = SC.adb_items("127.0.0.1:16384", "cr", True, self.ask_for(self.GOOD))
        self.assertTrue(all(i["ok"] is True for i in items), items)

    def test_root_build_is_the_one_the_reader_was_made_for(self):
        """The build Check setup asks for in root mode has the addresses written in cr_reader.c."""
        import build_profiles
        source = (Path(SC.__file__).resolve().parent.parent / "probe" / "cr_reader.c").read_text(encoding="utf-8")
        reader = {int(v, 16) for v in re.findall(r"static uintptr_t k\w+Vtable = (0x[0-9a-fA-F]+)", source)}
        self.assertTrue(reader & set(build_profiles.get_profile(SC.CR_BUILDS[0], "x86_64")["vtables"]))
        self.assertFalse(reader & set(build_profiles.get_profile(160635013, "x86_64")["vtables"]))

    def test_every_known_build_is_known_everywhere(self):
        """A game version is added in five places: they must agree, or Light refuses or misreads that version."""
        import light_bridge as LB
        from rootless import game_build, rich_view
        source = (Path(SC.__file__).resolve().parent.parent / "probe" / "cr_reader.c").read_text(encoding="utf-8")
        table = re.findall(r'\{"([0-9a-f]{40})", (0x[0-9a-f]+|0)\},\s*// \S+ \((\d+)\)', source)
        self.assertEqual(tuple(int(v) for _i, _s, v in table), SC.CR_BUILDS)
        self.assertEqual(tuple(i for i, _s, _v in table), LB.CR_LIBG_BUILD_IDS)
        self.assertEqual({int(v): int(s, 16) for _i, s, v in table}, rich_view.TABLE_SHIFT)
        old = game_build.layout(SC.CR_BUILDS[0])
        for _i, shift, version in table:
            new = game_build.layout(int(version))
            self.assertIs(game_build.build_offsets(int(version)), game_build.build_offsets(SC.CR_BUILDS[0]))
            for name in ("targeting", "champion", "projectile", "area_effect", "bomb"):
                self.assertEqual(int(new[name + "_vtable"], 16), int(old[name + "_vtable"], 16) + int(shift, 16), name)

    def test_adb_problems_have_fixes(self):
        bad = {**self.GOOD, "wm size": "Physical size: 1080x1920\n", "su -c id": "su: not found\n",
               "dumpsys package": "versionCode=160635013\nversionName=16.635.13\n", "pidof": ""}
        items = {i["name"]: i for i in SC.adb_items("s", "cr", True, self.ask_for(bad))}
        for name in ("Screen size", "Root", "Clash Royale version"):
            self.assertIs(items[name]["ok"], False)
            self.assertTrue(items[name]["fix"])
        self.assertIsNone(items["Game open"]["ok"])
        nulls = {**self.GOOD, "dumpsys package": "versionCode=1\nversionName=16.635\n"}
        items = {i["name"]: i for i in SC.adb_items("s", "nr", True, self.ask_for(nulls))}
        self.assertIs(items["Null's Royale version"]["ok"], True)
        self.assertIs(SC.adb_items("s", "cr", False, self.ask_for({}))[0]["ok"], False)

    def test_rootless(self):
        ok = SC.rootless_items(lambda: {"reader": True, "touch": True, "instance": 0, "game": 172612006,
                                        "screen": "900x2000", "message": ""})
        self.assertTrue(all(i["ok"] is True for i in ok), ok)
        old = {i["name"]: i for i in SC.rootless_items(lambda: {"reader": True, "touch": True, "game": 160635013})}
        self.assertIsNone(old["Clash Royale version"]["ok"])          # works, basic view only
        self.assertIs(SC.rootless_items(lambda: None)[0]["ok"], False)
        self.assertIs(SC.rootless_items(lambda: {"ok": False, "error": "boom"})[0]["ok"], False)

    def test_report_has_no_user_folder(self):
        home = str(Path.home())
        items = [SC.item("PC", "Light AI's Python", True, home + "\\Light\\.venv\\Scripts\\python.exe"),
                 SC.item("MuMu", "Root", False, "off", "Enable root")]
        text = SC.report(items, "cr", "1.5.0", True)
        self.assertNotIn(home, text)
        self.assertIn("[FAIL] MuMu · Root: off", text)
        self.assertEqual(SC.summary(items)["bad"], 1)

    def test_session_items(self):
        cfg = {**A.DEFAULT_CFG, "tr_down": 60, "emotes": "nice_low"}
        items = {i["name"]: i for i in SC.session_items(cfg, lambda: (True, "+30"))}
        self.assertIs(items["End-screen reading (Windows OCR)"]["ok"], True)
        self.assertIs(items["Emote button"]["ok"], True)
        self.assertEqual(SC.session_items(A.DEFAULT_CFG, lambda: (False, "")), [])


# ----------------------------------------------------------------------------- bridge
class TileGuardTest(unittest.TestCase):
    def obs(self, rows):
        return SimpleNamespace(action_mask=SimpleNamespace(placement_masks={"0": {"row_major": rows}}))

    def test_mask(self):
        rows = tuple(tuple(r >= 16 for _ in range(18)) for r in range(32))      # only rows 16+ allowed
        self.assertTrue(B._tile_is_legal(self.obs(rows), 0, 3, 20))
        self.assertFalse(B._tile_is_legal(self.obs(rows), 0, 3, 10))
        self.assertFalse(B._tile_is_legal(self.obs(rows), 0, 30, 20))           # outside the arena
        self.assertFalse(B._tile_is_refused(self.obs(rows), 0, 3, 15))          # next to a legal tile: the game moves it
        self.assertTrue(B._tile_is_refused(self.obs(rows), 0, 3, 14))           # two tiles away: refused
        self.assertTrue(B._tile_is_legal(self.obs(rows), 2, 3, 10))             # no mask for this slot
        self.assertTrue(B._tile_is_legal(SimpleNamespace(), 0, 3, 10))          # no mask at all
        tracker = B.PendingActionTracker()
        tracker.mark_failed(0, 3, 10)                                            # off only after a failed play
        self.assertTrue(B._tile_is_legal(self.obs(rows), 0, 3, 10, tracker))


class RatingTest(unittest.TestCase):
    def automator(self, friendly=False):
        auto = mock.Mock()
        auto._screen_kind.return_value = "result"
        auto._friendly_result.return_value = friendly
        auto._screen.return_value = (2, 2, b"\x00" * 16)
        return auto

    def test_reads_and_stops(self):
        s = SR.SessionRating(SR.RuleConfig(down=50))
        with mock.patch.object(SR, "read_result_delta", side_effect=[(-30, "-30"), (-30, "-30")]), \
                mock.patch.object(B.time, "sleep"):
            self.assertIsNone(B._rating_after_match(s, self.automator(), False))
            self.assertIn("dropped 60", B._rating_after_match(s, self.automator(), False))

    def test_friendly_and_unreadable(self):
        s = SR.SessionRating(SR.RuleConfig(down=50, floor_on=True, current=5000, floor=4000))
        with mock.patch.object(SR, "read_result_delta") as read, mock.patch.object(B.time, "sleep"):
            self.assertIsNone(B._rating_after_match(s, self.automator(friendly=True), True))
            read.assert_not_called()
            read.return_value = (None, "???")
            self.assertIsNone(B._rating_after_match(s, self.automator(), True))
        self.assertEqual((s.tracker.unread, s.tracker.net, s.rc.current), (1, 30, 5030))      # counted as a usual win

    def test_steps_need_no_reading(self):
        s = SR.SessionRating(SR.RuleConfig(ladder="steps", down=2))
        auto = self.automator()
        self.assertIsNone(B._rating_after_match(s, auto, False))
        self.assertIn("dropped 2", B._rating_after_match(s, auto, False))
        auto._screen.assert_not_called()

    def test_the_series_stops_on_a_rule(self):
        auto = mock.Mock()
        auto._in_battle.return_value = False
        auto._screen_kind.return_value = "result"
        auto.stop_reason = ""
        auto._friendly_result.return_value = False
        auto._screen.return_value = (2, 2, b"\x00" * 16)
        auto.start_next_match.return_value = True
        auto.wait_new_battle.return_value = True
        ok = {"terminated": True, "won": False}
        rules = json.dumps(SR.RuleConfig(down=50).to_dict())
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(B, "Probe", return_value=mock.Mock(instance_index=0)), \
                mock.patch.object(B, "Gate") as gate, mock.patch.object(B, "_load_model"), \
                mock.patch.object(B, "Touch"), mock.patch.object(B, "detect_resolution", return_value=None), \
                mock.patch.object(B, "MatchAutomator", return_value=auto), mock.patch.object(B, "_tee_stdout"), \
                mock.patch.dict("os.environ", {"LIGHT_ROOTLESS": "0"}), \
                mock.patch.object(SR, "read_result_delta", return_value=(-30, "-30")), \
                mock.patch.object(B.time, "sleep"), \
                mock.patch.object(B, "run_single_match", side_effect=[ok, ok, ok, ok]) as match:
            gate.return_value.verify_start.return_value = {"attestation": {}}
            args = B.parse_args(["--loop-matches", "4", "--auto-ui", "--artifact-dir", tmp, "--rating-rules", rules])
            args.artifact_dir = Path(tmp)
            B.run(args)
        self.assertEqual(match.call_count, 2)            # -30, -60: stopped before the third battle
        self.assertEqual(auto.start_next_match.call_count, 2)  # Play Again at the start, then once between


class EmoteStepTest(unittest.TestCase):
    def test_opens_the_menu_at_match_start(self):
        towers = [SimpleNamespace(owner=o, position=(9000 if k == "king" else (3500 if s else 14500), 0),
                                  tower_kind=k, hitpoints=3000.0)
                  for o in (0, 1) for k, s in (("king", 0), ("princess", 0), ("princess", 1))]
        obs = SimpleNamespace(towers=towers, tick=40, pending_actions=())
        taps = []
        touch = SimpleNamespace(geometry=SimpleNamespace(width=900, height=2000), dry_run=False, last_play=0.0,
                                tap=lambda x, y: taps.append((x, y)))
        engine = EM.EmoteEngine("nice_low", random.Random(0))
        engine._react = lambda ev: "goblin_kiss" if ev == "match_start" else None
        tapper = EM.EmoteTapper(touch, (86, 1770))
        record = {"threats_near": 0}
        self.assertTrue(B._emote_step(engine, tapper, touch, obs, {"crownsRaw": (0, 0)}, 0, {"act_prob": 0.1}, record))
        self.assertEqual((record["emote"], taps), ("goblin_kiss", [(86, 1770)]))


# ----------------------------------------------------------------------------- app
API = next(c for c in vars(A).values() if isinstance(c, type) and "start_ai" in vars(c))


class AppTest(unittest.TestCase):
    def app(self, **cfg):
        a = object.__new__(API)
        a._cfg = {**A.DEFAULT_CFG, **cfg}
        a._lock, a._logs, a._log_id = threading.Lock(), [], 0
        a._world_models, a._prefs = {}, {}
        a._save_prefs = lambda **k: None
        a._status_seq = 0
        return a

    def test_cfg_checks(self):
        a = self.app()
        self.assertFalse(a.set_cfg("emotes", "cheeky_max")["ok"])
        self.assertTrue(a.set_cfg("emotes", "nice_medium")["ok"])
        self.assertFalse(a.set_cfg("emote_btn", "abc")["ok"])
        self.assertEqual(a.set_cfg("emote_btn", " 90, 1760")["value"], "90,1760")
        self.assertEqual(a.set_cfg("tr_down", -5)["value"], 0)
        self.assertEqual(a.set_cfg("tr_cur", -120)["value"], -120)
        self.assertFalse(a.set_cfg("ladder", "gems")["ok"])

    def test_rating_line_keeps_the_current_number(self):
        a = self.app(tr_cur=5000)
        a._rating = None
        a._handle_line('RATING = {"ladder": "trophies", "unit": "trophies", "delta": -29, "current": 4971, '
                       '"track_current": true, "net": -29, "peak": 0, "drawdown": 29, "matches": 1, "unread": 0}')
        self.assertEqual(a._cfg["tr_cur"], 4971)
        self.assertIn("trophies -29", a._logs[-1]["m"])


if __name__ == "__main__":
    unittest.main()
