"""GolemSmash on Light AI 1.4.0: checks the whole way from a reader frame to a tap, plus the small rules around it.
Nothing is tapped and no emulator is needed.   python -B test_golemsmash_140.py [model.onnx]"""
import copy, json, os, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
os.environ.setdefault("LIGHT_GS_BP_WAKE", "0")
import numpy as np
import light_app, light_bridge as b, light_launcher as L, golemsmash_adapter as g
from native_runner.training.v4.factory import production_semantic_bundle
from test_light_bridge import _sample_raw
AGENT = Path(__file__).resolve().parent
DECK = (26000043, 26000018, 28000008, 26000087, 26000048, 28000000, 26000009, 26000013)
MODEL = Path(sys.argv[1]) if len(sys.argv) > 1 else next(iter(sorted((AGENT.parent / "modele").glob("golemsmash*.onnx"))), None)
def frame(tick, owner, elixir=9.0, hand=(0, 1, 2, 3), ended=False):
    raw = _sample_raw(tick, elixir=elixir)
    for o in raw["objects"]:
        if o["kind"].startswith("tower"): o["dataGlobalId"] += 30000000
        if owner: o["owner"] ^= 1; o["x"], o["y"] = 18000 - o["x"], 32000 - o["y"]
    me = {"owner": owner, "elixir": elixir, "nextCard": {"cardId": DECK[4]}, "deck": [{"cardId": c, "deckSlot": i, "cardParameter": 1 if i in (2, 6) else 2 if i == 1 else 0} for i, c in enumerate(DECK)], "cycle": [{"cardId": c} for c in DECK[4:]]}
    me["hand"] = [{"handIndex": k, "cardId": me["deck"][k]["cardId"], "deckSlot": k, "cardParameter": me["deck"][k]["cardParameter"], "cost": (8, 4, 2, 4)[k]} for k in hand]
    foe = {"owner": 1 - owner, "elixir": 0.0, "hand": [], "deck": [], "cycle": []}
    raw["players"] = [me, foe] if owner == 0 else [foe, me]; raw.update(ended=ended, winner=owner if ended else None, crownsRaw=[3, 0] if ended else [0, 0]); return raw
class Reader(b.Probe):
    def __init__(self, owner, n): self.owner, self.n, self.i, self.last_ok, self.last_rich = owner, n, 0, 0.0, None
    def request(self, command, *, tries=3):
        self.attempts = []
        if command not in ("observe", "observe-atomic"): return {"ok": True}
        self.i += 1; hand = (0, 2, 3) if self.i % 5 == 3 else (0, 1, 2, 3); raw = frame(95 + 5 * self.i, self.owner, hand=hand, ended=self.i > self.n); rich = copy.deepcopy(raw); rich["objects"][-1].update(deploying=True, deployRemainingMs=300, deployTimeMs=1000)
        if self.i % 7 == 5: raise b.BridgeError("no rich frame")                 # the bridge then reads an ordinary frame
        return {"ok": True, "ordinary": raw, "rich": rich} if command == "observe-atomic" else raw
def loop(owner, loaded, refuse=False, play=True):
    n = 40; reader = Reader(owner, n); taps = []; checks = []; geom = b.Geometry(); touch = b.Touch("no-adb", "no-serial", geom, dry_run=True); touch.dry_run = False
    touch.play = lambda o, slot, col, row, use_swipe=False: (taps.append((slot, col, row)), {"ok": True})[1]; touch.activate_ability = lambda source_entity=None, slot=1: (taps.append(("ability", slot)), {"ability": (0, 0)})[1]
    def verify(status):
        checks.append(1)
        if refuse and len(checks) == 2: raise b.BridgeError("refusing: test")
    draw = g.GolemSmashSession._sample; calls = []
    def sample(self, flp, tlp, m, hand_ids=None):
        calls.append(1); a = draw(self, flp, tlp, m, hand_ids); open_ = np.nonzero(m[1:g.FIRST_ABILITY])[0]
        return int(1 + open_[len(open_) // 2]) if play and a == 0 and len(calls) % 9 == 4 and len(open_) else a     # force some plays, the board is made up
    args = b.parse_args(["--checkpoint", str(MODEL)]); args.no_record = True
    with tempfile.TemporaryDirectory() as td, patch.object(b, "wait_for_battle", return_value=frame(95, owner)), patch.object(b, "_read_battle_info", return_value={}), patch("native_runner.rich_telemetry_adapter.bind_rich_telemetry", lambda raw, rich: None), patch.object(g.GolemSmashSession, "_sample", sample), patch.object(b.ReadPacer, "wait_s", lambda self, now: 0.0), patch("builtins.print", lambda *a, **k: None):
        try: b.run_single_match(args, probe=reader, gate=NS(verify_tick=verify), identity={"attestation": {}}, loaded=loaded, bundle=production_semantic_bundle(), geometry=geom, touch=touch, out=Path(td), force_owner=owner)
        except b.BridgeError as e: assert refuse and "refusing" in str(e), e
        D = [json.loads(l) for l in (Path(td) / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    bad = [d["error"] for d in D if "error" in d]; assert not bad, f"decisions skipped: {bad[:2]}"; return len(D), taps, len(checks)
def test_whole_loop_both_sides(S):
    for owner in (0, 1):
        n, taps, _ = loop(owner, S); assert n >= 30 and taps, (n, taps); assert all(0 <= t[1] < 18 and 0 <= t[2] < 32 for t in taps if t[0] != "ability")
def test_a_side_not_proved_is_checked_on_screen(S):
    """A whole battle where the reader is not sure: the elixir bar confirms the side, corrects it, or the battle is not counted."""
    class Unsure(Reader):
        def request(self, command, *, tries=3):
            res = super().request(command, tries=tries)
            for f in ([res["ordinary"]] if "ordinary" in res else [res] if "players" in res else []): f["sideKnown"] = False; f["players"].sort(key=lambda p: p["owner"] != self.owner)
            return res
        def side_frame(self): return {"players": [{"owner": self.owner, "elixir": 2.0, "hand": []}, {"owner": 1 - self.owner, "elixir": 7.0, "hand": []}]}
        def set_local_side(self, side, remember=True): self.told = side
    for shown, want in ((2.3, True), (7.4, "switch"), (None, None)):
        first = frame(95, 0); first["sideKnown"] = False; reader = Unsure(0, 40); args = b.parse_args(["--checkpoint", str(MODEL)]); args.no_record = True
        touch = b.Touch("no-adb", "no-serial", b.Geometry(), dry_run=True)
        with tempfile.TemporaryDirectory() as td, patch.object(b, "wait_for_battle", return_value=first), patch.object(b, "_read_battle_info", return_value={}), patch("native_runner.rich_telemetry_adapter.bind_rich_telemetry", lambda raw, rich: None), patch.object(b.ReadPacer, "wait_s", lambda self, now: 0.0), patch.object(b, "_screen_elixir", lambda t: shown), patch.object(b, "_remember_account", lambda a: None), patch.object(b.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.1))), patch("builtins.print", lambda *a, **k: None):
            try: got = b.run_single_match(args, probe=reader, gate=NS(verify_tick=lambda s: None), identity={"attestation": {}}, loaded=S, bundle=production_semantic_bundle(), geometry=b.Geometry(), touch=touch, out=Path(td))["won"]
            except b.SideSwitch as e: got = "switch"; assert e.owner == 1 == reader.told and e.tick > 95
        assert got == want, (shown, got, want)
def test_refusing_probe_stops_before_the_next_tap(S):
    n, _, checks = loop(0, S, refuse=True); assert checks == 2 and n == 10, (n, checks)
def test_rich_frame_is_known_from_the_start(S):
    s = g.GolemSmashSession(S, owner=0); assert hasattr(s, "rich") and s.rich is None; s.rich = {"tick": 1}; s.start_episode(None); assert s.rich is None
def test_closed_cells_are_closed_for_every_card(S):
    for owner in (0, 1):
        s = g.GolemSmashSession(S, owner=owner); raw = frame(200, owner); ob = b.build_observation(raw, owner, production_semantic_bundle(), b.RULESET_ID, pending_tracker=b.PendingActionTracker(owner=owner), event_tracker=b.EventTracker(), opponent_tracker=b.OpponentDeckTracker(1 - owner))
        s.start_episode(ob); s.raw = raw; m0 = s._encode(ob)[1].copy(); tile = int(np.nonzero(m0[1:577])[0][40]); r, c = divmod(tile, 18); s.blocked_cells = (((17 - c, r) if owner == 0 else (c, 31 - r)),); m1 = s._encode(ob)[1]; d = np.nonzero(m0 != m1)[0]; assert len(d) and all((i - 1) % 576 == tile for i in d), (owner, tile, d)
def test_evolution_count_survives_a_missing_card(S):
    s = g.GolemSmashSession(S, owner=0); deck = frame(100, 0)["players"][0]["deck"]; hand = lambda ks: {k: {"deckSlot": k, "cardId": DECK[k]} for k in ks}
    s._own_evo_counts(hand((0, 1, 2, 3)), deck); a = s._own_evo_counts(hand((0, 1, 3)), deck)[2]["progress"]; z = s._own_evo_counts(hand((0, 1, 2, 3)), deck)[2]["progress"]; assert a == z == 0; h = hand((0, 1, 3)); h[2] = {"deckSlot": 4, "cardId": DECK[4]}; assert s._own_evo_counts(h, deck)[2]["progress"] == 1
def test_no_elixir_value_is_no_payment(S):
    e = NS(owner=0, card_id=DECK[1], cost=4.0, pre_elixir=9.0, shared=0.0, overlap=False, pre_object_ids=frozenset(), requested_tick=100); f = b.GolemPendingActionTracker._seen_on_board; assert not f(e, {"owner": 0}, {"objects": []}) and f(e, {"owner": 0, "elixir": 5.0}, {"objects": []})
def test_no_decision_on_an_old_picture(S):
    """The elixir stays just under a price, so the bridge looks early at every decision, and four in ten reads fail. No decision may use a picture from before a failed read."""
    import random; draw = random.Random(3); C = {"t": 1000.0}; tick = lambda: int((C["t"] - 1000.0) * 20) + 95; ages = []
    class Slow(Reader):
        k = 0
        def request(self, command, *, tries=3):
            self.attempts = []
            if command not in ("observe", "observe-atomic"): return {"ok": True}
            self.k += 1; C["t"] += 0.012
            if self.k > 20 and draw.random() < 0.4: C["t"] += 0.03; raise b.BridgeError("no answer")
            t = tick(); raw = frame(t, 0, elixir=3.95, ended=t > 900); return {"ok": True, "ordinary": raw, "rich": copy.deepcopy(raw)} if command == "observe-atomic" else raw
    def sample(self, flp, tlp, m, hand_ids=None): ages.append((C["t"] - 1000.0) * 20 + 95 - self.last_tick); return 0
    now = lambda: C["t"]; sleep = lambda s: C.__setitem__("t", C["t"] + max(0.0, s)); touch = b.Touch("no-adb", "no-serial", b.Geometry(), dry_run=True); args = b.parse_args(["--checkpoint", str(MODEL)]); args.no_record = True
    with patch.dict(os.environ, {"LIGHT_GS_BP_WAKE": "1"}), tempfile.TemporaryDirectory() as td, patch.object(b, "wait_for_battle", return_value=frame(95, 0)), patch.object(b, "_read_battle_info", return_value={}), patch("native_runner.rich_telemetry_adapter.bind_rich_telemetry", lambda raw, rich: None), patch.object(g.GolemSmashSession, "_sample", sample), patch.object(time, "sleep", sleep), patch.object(time, "monotonic", now), patch.object(time, "perf_counter", now), patch("builtins.print", lambda *a, **k: None):
        b.run_single_match(args, probe=Slow(0, 9999), gate=NS(verify_tick=lambda s: None), identity={"attestation": {}}, loaded=S, bundle=production_semantic_bundle(), geometry=b.Geometry(), touch=touch, out=Path(td), force_owner=0)
    assert len(ages) > 20 and max(ages) < 3.0, (len(ages), max(ages))
def test_level_ups_of_the_hero_are_seen(S):
    s = g.GolemSmashSession(S, owner=0); lv = []
    for t, raw_level, hp in ((200, 10, 1390), (205, 10, 1390), (230, 13, 1840), (260, 9, 1270)):
        raw = frame(t, 0); raw["objects"].append({"nativeObjectId": 700, "owner": 0, "kind": "troop", "name": "MiniPekkaHero", "cardId": DECK[1], "dataGlobalId": 34000018, "x": 5000, "y": 11000, "hp": hp, "maxHp": hp, "shield": 0, "levelRaw": raw_level, "stateRaw": 1, "tags": 0, "landTick": 100})
        ob = b.build_observation(raw, 0, production_semantic_bundle(), b.RULESET_ID, pending_tracker=b.PendingActionTracker(owner=0), event_tracker=b.EventTracker(), opponent_tracker=b.OpponentDeckTracker(1))
        if t == 200: s.start_episode(ob)
        s.raw = raw; o = s._encode(ob)[0]; e = o[g.HEADER:g.HEADER + int(o[g.H["entity_count"]]) * g.ENT].reshape(-1, g.ENT); s.last_tick = t; lv.append(max(int(q[g.E["level"]]) for q in e if q[g.E["row"]] >= 0 and S.names[q[g.E["row"]]].startswith("MiniPekka")))
    assert lv == [S.level, S.level, S.level + 3, S.level - 1], lv      # his own ability, then the pulse of an Evo Electro Giant
def test_every_enemy_card_is_counted(S):
    """Merge Maiden carries the Knight's number, the Hero Goblins their own unit name. Flag and ability goblins are no card. A real Knight stays a Knight."""
    s = g.GolemSmashSession(S, owner=0); N = S.names; objs = []; oid = [800]; tr = (b.PendingActionTracker(owner=0), b.EventTracker(), b.OpponentDeckTracker(1))
    def unit(name, card, x, y, hp=500): oid[0] += 1; return {"nativeObjectId": oid[0], "owner": 1, "kind": "troop", "name": name, "cardId": card, "dataGlobalId": 34000000 + oid[0], "x": x, "y": y, "hp": hp, "maxHp": hp, "shield": 0, "levelRaw": 10, "stateRaw": 4, "tags": 0, "landTick": -1, "deploying": True, "deployRemainingMs": 900}
    steps = [(200, []), (205, [unit("MergeMaiden_Normal", 26000000, 3500, 21500)]), (260, [unit("GoblinHero", 203000002, x, y) for x in (13739, 15261) for y in (17500, 18261)]), (320, [unit("GoblinHero_Flag_Building", 203000002, 14500, 15500)]), (330, [unit("Goblin_dummy", 203000002, x, 15500) for x in (13500, 15500)]), (400, [unit("Knight", 26000000, 9500, 20500)]), (900, [unit("MergeMaiden_Mounted", 26000000, 3500, 25500)]), (905, [])]; got = {}
    for t, new in steps:
        objs += new; raw = frame(t, 0); raw["objects"] += copy.deepcopy(objs); ob = b.build_observation(raw, 0, production_semantic_bundle(), b.RULESET_ID, pending_tracker=tr[0], event_tracker=tr[1], opponent_tracker=tr[2])
        if t == 200: s.start_episode(ob)
        s.raw = raw; e0 = s.enemy_elixir; out = []
        with patch.object(g.GolemSmashSession, "_sample", lambda self, *a, **k: 0), patch.object(g.GolemSmashSession, "_dump", lambda self, o, m, act, p: out.append(o.copy())): s.decide(ob)
        o = out[-1]; got[t] = round(s.enemy_elixir - e0, 2)
    rows = o[g.H["enemy_play"]:g.H["enemy_play"] + 72].reshape(8, 9)[:int(o[g.H["enemy_play_count"]])]; names = [(N[r[0]], N[r[1]], int(r[2])) for r in rows]
    assert names == [("MergeMaiden", "MergeMaiden_Mounted", 0), ("Knight", "Knight", 0), ("Goblins", "Goblins_hero", 2), ("MergeMaiden", "MergeMaiden_Normal", 0), ("Musketeer", "Musketeer", 0)], names      # newest first, the Musketeer is in every frame
    seen = [N[i] for i in o[g.H["enemy_seen"]:g.H["enemy_seen"] + 8] if i >= 0]; assert seen == ["Musketeer", "MergeMaiden", "Goblins", "Knight"], seen
    assert abs(s.enemy_elixir - 3.02) < 0.1, (s.enemy_elixir, got)      # 0 after the Knight, 505 ticks of new elixir (9.02), 6 for the mounted Maiden
    assert abs(got[330] + 0.82) < 0.05, got                               # the ability of the Hero Goblins costs 1
def test_only_what_a_player_can_see(S):
    """A Miner under the ground: no card, no price, no deck entry. He comes up: all of it at once, the elixir as if paid at the start. A unit that waits to deploy is not on the board. The aim of an enemy spell stays hidden even with a wrong card number."""
    for owner in (0, 1):
        s = g.GolemSmashSession(S, owner=owner); N = S.names; tr = (b.PendingActionTracker(owner=owner), b.EventTracker(), b.OpponentDeckTracker(1 - owner)); far = 29000 if owner == 0 else 3000; near = 6500 if owner == 0 else 25500; see = {}
        def foe(i, name, card, y, state, **k): return {"nativeObjectId": i, "owner": 1 - owner, "kind": "troop", "name": name, "cardId": card, "dataGlobalId": 34000000 + i, "x": 9000, "y": y, "hp": 500, "maxHp": 500, "shield": 0, "levelRaw": 10, "stateRaw": state, "tags": 0, "landTick": -1, **k}
        spell = {"nativeObjectId": 930, "owner": 1 - owner, "kind": "projectile", "name": "FireballSpell", "cardId": 26000000, "x": 9000, "y": far, "projectile": {"destinationX": 3500, "destinationY": near}}
        up = foe(900, "Miner", 26000032, near, 4, deploying=True, deployRemainingMs=900)
        for t, objs in ((200, []), (205, [foe(900, "Miner", 26000032, far, 6, visibilityState="burrowed"), foe(910, "Minion", 26000005, far, 11), spell]), (225, [foe(900, "Miner", 26000032, 16000, 6, visibilityState="burrowed")]), (240, [up]), (245, [up])):
            raw = frame(t, owner); raw["objects"] += copy.deepcopy(objs); ob = b.build_observation(raw, owner, production_semantic_bundle(), b.RULESET_ID, pending_tracker=tr[0], event_tracker=tr[1], opponent_tracker=tr[2])
            if t == 200: s.start_episode(ob); s.enemy_elixir = 10.0
            s.raw = raw; out = []
            with patch.object(g.GolemSmashSession, "_sample", lambda self, *a, **k: 0), patch.object(g.GolemSmashSession, "_dump", lambda self, o, m, act, p: out.append(o.copy())): s.decide(ob)
            o = out[-1]; e = o[g.HEADER:g.HEADER + int(o[g.H["entity_count"]]) * g.ENT].reshape(-1, g.ENT); dig = next((q for q in o[g.H["enemy_play"]:g.H["enemy_play"] + 72].reshape(8, 9) if q[6] == g.PLAY_TUNNEL), [None] * 9); see[t] = (dig[0], dig[7], round(o[g.H["enemy_elixir"]] / 1e4, 2), [N[i] for i in o[g.H["enemy_seen"]:g.H["enemy_seen"] + 8] if i >= 0], [N[q[g.E["row"]]] for q in e if q[g.E["side"]] == 1 and q[g.E["row"]] >= 0], [tuple(q[[g.E["aim_x"], g.E["aim_y"]]]) for q in e if q[g.E["kind"]] == 3])
        assert see[205][0] == see[225][0] == -1 and see[205][1] == 0 and "Miner" not in see[225][3] + see[205][4] + see[225][4], see
        assert "Minion" not in see[205][4] and see[205][5] == [(-1, -1)], see[205]
        assert N[see[245][0]] == "Miner" and "Miner" in see[245][3] and abs(see[205][2] - (see[200][2] + 5 / 56 - 3)) < 0.1 and abs(see[245][2] - max(0, see[205][2] + 40 / 56 - 3)) < 0.1, see      # Minions are paid at once, the Miner when he comes up
def test_forms_belong_to_their_own_card(S):
    base = b.GolemPendingActionTracker._base
    for form, card in g.S90_FORM_TO_BASE.items(): assert base(form) == base(card) == card, (form, card)
    assert base(13000085) == 28000008 != base(26000085) and base(13000000) == 26000000 != base(27000000)
def test_confirmation_evidence(S):
    t = b.GolemPendingActionTracker(owner=0)
    def add(slot, cid, cost):
        t.register(owner=0,hand_slot=slot,card_id=cid,cost=cost,col=3,row=20,tick=100,
                   pre_elixir=8.0,pre_object_ids=frozenset(),now=0)
    add(0, 26000013, 2)
    shot = dict(owner=0, cardId=26000013, kind="spell", landTick=125, nativeObjectId=42)
    raw = frame(110, 0, 8.0, (1, 2, 3))
    raw["objects"] = [shot]
    for kind in ("spell", "projectile"):
        shot["kind"] = kind
        assert not t.reconcile(raw, now=.5)
    raw["players"][0]["hand"].append(dict(handIndex=0,cardId=-1))
    assert not t.reconcile(raw, now=2.3) and t.pending          # the game itself is late (10 ticks in 2.3 s): wait
    assert not t.reconcile(dict(raw, tick=150), now=2.4)
    assert t.evidence[-1]["proof"] == "timeout"
    add(0, 26000043, 8)
    raw["players"][0]["hand"][-1]["cardId"]=13000043
    assert not t.reconcile(raw, now=.1)
    raw["objects"] = [dict(shot, kind="troop", cardId=26000043, name="AngryBarbarian")]
    assert t.reconcile(raw, now=.2) and t.evidence[-1]["spawn_id"] == 42
    assert t.evidence[-1]["proof"] == "spawn"
    add(0, 26000048, 4)
    raw["players"][0]["hand"][-1]["cardId"]=26000048
    raw["objects"] = [dict(shot, kind="troop", cardId=26000048, name="Bat")]
    assert not t.reconcile(raw, now=.3)
    raw["objects"].append(dict(shot, kind="troop", cardId=26000048, name="DarkWitch", nativeObjectId=43))
    assert t.reconcile(raw, now=.5) and t.evidence[-1]["spawn_id"] == 43
    t.spend_ability(1, 8, now=1)
    t.spend_ability(1, 8, now=1.1)
    t.reconcile(frame(125, 0, 7.05), now=1.25)
    assert t.reserved_elixir == 1
    t.reconcile(frame(130, 0, 6.05), now=1.5)
    assert t.reserved_elixir == 0
def test_replay_flags(S):
    t=b.GolemPendingActionTracker(owner=0)
    for tick in (10, 15, 34, 54, 58): t.note_decision(tick)
    data=dict(terminated=True,won=False,crowns=[0,0],final_tick=778)
    assert t.quality(data)["outcome_review"] == ["early_scoreless_end"]
    assert t.quality(data)["decision_gaps_20_ticks"] == [[34,54]]
    assert not t.quality(dict(data,final_tick=6000))["outcome_review"]
def test_touches_and_watch_mode(S):
    """Whatever the humanized touch settings say: GolemSmash taps the exact centre of the tile, without idle touches and curved drags."""
    with patch.dict(os.environ, {"GS_OBSERVE_ONLY": "1"}): cfg = b.parse_args(["--checkpoint", str(MODEL), "--auto-ui"]); assert cfg.observe_only and not cfg.auto_ui and not b.parse_args(["--checkpoint", "other.pt"]).observe_only
    with patch.dict(os.environ, {"LIGHT_HUMAN_TOUCH": "1", "LIGHT_HUMAN_DRAG_RATE": "0.25"}):
        touch = b.Touch("no-adb", "no-serial", b.Geometry(), dry_run=True); assert touch._human_drag_rate == 0.25 and touch._hover_enabled; touch._human = object()
        args = b.parse_args(["--checkpoint", str(MODEL)]); args.no_record = True
        with tempfile.TemporaryDirectory() as td, patch.object(b, "wait_for_battle", return_value=frame(95, 0)), patch.object(b, "_read_battle_info", return_value={}), patch("native_runner.rich_telemetry_adapter.bind_rich_telemetry", lambda raw, rich: None), patch.object(time, "sleep", lambda s: None), patch("builtins.print", lambda *a, **k: None):
            b.run_single_match(args, probe=Reader(0, 3), gate=NS(verify_tick=lambda s: None), identity={"attestation": {}}, loaded=S, bundle=production_semantic_bundle(), geometry=b.Geometry(), touch=touch, out=Path(td), force_owner=0)
        assert touch._human_drag_rate == 0.0 and not touch._hover_enabled and touch._human is None
        hits = []; touch.dry_run = False; touch._fast = NS(human_ready=True, place=lambda *a: hits.append(a) or True, stroke=lambda *a: 1 / 0); touch._device_point = lambda x, y: (x, y)
        for owner in (0, 1):
            for col in range(18):
                for row in range(32): touch.play(owner, 2, col, row, use_swipe=False); assert hits[-1] == (*touch.geometry.card_point(2), *touch.geometry.arena_point(col, row, owner))
def test_only_a_real_golemsmash_locks_the_touch_switches(S):
    app = object.__new__(light_app.Api); app._cfg = {"world": "cr", "rootless": True}; gs, other = {"bridge": L.BRIDGE_GOLEMSMASH, "name": "a.onnx", "path": MODEL}, {"bridge": L.BRIDGE_LIGHT_V4, "name": "golemsmash-comparison.pt", "path": MODEL}
    with tempfile.TemporaryDirectory() as td:
        x = Path(td) / "unrelated.onnx"; x.write_bytes(b"another model" * 50); assert not app._gs_plain_taps({"bridge": L.BRIDGE_GOLEMSMASH, "name": x.name, "path": x}) and not app._gs_plain_taps({**gs, "path": Path(td) / "gone.onnx"})
    assert app._gs_plain_taps(gs) and not app._gs_plain_taps(other)
def test_the_started_model_gets_the_reader_the_user_chose(S):
    """PLAY with GolemSmash follows the Rootless switch, like every other model."""
    gs, other = {"bridge": L.BRIDGE_GOLEMSMASH, "name": "a.onnx", "path": MODEL, "mb": 1.0}, {"bridge": L.BRIDGE_LIGHT_V4, "name": "b.pt", "path": "b.pt", "mb": 1.0}
    def start(info, rootless, probe=True):
        app = object.__new__(light_app.Api); seen, asked = {}, []; app._cfg = {"world": "cr", "rootless": rootless, "adb": "x", "port": 1, "dev": "cpu", "matches": 1, "mode": "", "rich": True, "safe": True, "auto": False, "stop3": False}; app._selected, app._cancel_start = info, False
        app._ensure_probe_ready = lambda: (asked.append(1), probe)[1]; app._log = lambda *a: None
        def popen(cmd, **k): seen["rootless"] = k["env"]["LIGHT_ROOTLESS"]; raise RuntimeError("enough")
        with patch.object(light_app.subprocess, "Popen", popen):
            try: app._run_session(info, 1)
            except Exception: pass
        return seen.get("rootless"), bool(asked)
    for info in (gs, other): assert start(info, True) == ("1", False) and start(info, False) == ("0", True) and start(info, False, probe=False) == (None, True)
def test_the_bridge_plays_in_rootless(S):
    """The bridge starts GolemSmash with the Rootless reader too, with plain taps."""
    from rootless import rootless_probe
    with patch.dict(os.environ, LIGHT_ROOTLESS="1", LIGHT_HUMAN_TOUCH="1"), patch.object(rootless_probe, "RootlessProbe", lambda **k: NS(instance_index=0)), patch.object(b, "Gate", lambda *a, **k: NS(verify_start=lambda: {"attestation": {}})), patch.object(b, "_load_model", lambda *a: S), patch("native_runner.training.v4.factory.production_semantic_bundle", lambda: 1 / 0):
        try: b.run(b.parse_args(["--checkpoint", str(MODEL)])); raise AssertionError("the test stops at the bundle")
        except ZeroDivisionError: assert os.environ["LIGHT_HUMAN_TOUCH"] == "0"
def test_guessed_ability_timers_are_left_out(S):
    """Rootless adds its own guesses to the enemy ability timers, for the window. GolemSmash counts the timers of the game only, as with root."""
    ses = g.GolemSmashSession(S, owner=0); timer = {"owner": 1, "remainingCharges": 0, "remainingCooldownMs": 0}
    ses.raw = {"abilityTimers": [{**timer, "objectIds": [5000001]}, {**timer, "objectIds": [5000002], "estimated": True}]}; assert ses._enemy_ability_timers() == {5000001: (0, 0)}
def test_the_deck_is_checked(S):
    """Another deck, or the deck without its evolutions or hero: the app and the log say so."""
    names = {c: n for c, n in zip(DECK, ("AngryBarbarians", "MiniPekka", "Zap", "Phoenix", "DarkWitch", "Fireball", "Golem", "Bomber"))}; ses = g.GolemSmashSession(S, owner=0); good = [{"cardId": c, "cardParameter": 1 if n in ("Zap", "AngryBarbarians") else 2 if n == "MiniPekka" else 0} for c, n in names.items()]
    note = lambda deck: b._gs_deck_note(ses, S, {"players": [{"owner": 0, "deck": deck}]}, 0)
    if S.deck and set(S.deck) == set(names.values()) and sorted(S.deck_slots) == [0, 0, 0, 0, 0, 1, 1, 2]:
        assert note(good) is None, note(good); assert "Different: Knight" in note([{**good[0], "cardId": 26000000}] + good[1:]); assert "Zap without its evolution" in note([{**d, "cardParameter": 0} for d in good]); assert note(good[:5]) is None
        text, ids = light_app.Api._gs_deck(MODEL); assert ids == set(DECK) and "Hero Mini P.E.K.K.A" in text and "Evo Zap" in text and "Evo Elite Barbarians" in text, text
        app = object.__new__(light_app.Api); app._cfg = {"deck": L.DECK_AUTO}; app._selected = {"name": "a.onnx", "problem": None, "bridge": L.BRIDGE_GOLEMSMASH, "path": MODEL}; app._active_deck_cids = list(DECK); assert app._deck_banner()["kind"] == "ok"; app._active_deck_cids = [26000000, *DECK[1:]]; assert app._deck_banner()["kind"] == "bad"
    assert light_app.Api._gs_deck(Path(__file__)) is None
def test_rich_frames_whatever_the_switch_says(S):
    """The app can switch the rich observation off. GolemSmash still gets it."""
    seen = []; real = Reader.request
    def request(self, command, *, tries=3): seen.append(command); return real(self, command, tries=tries)
    args0 = b.parse_args
    with patch.object(Reader, "request", request), patch.object(b, "parse_args", lambda a: args0(list(a) + ["--no-rich"])): loop(0, S)
    assert seen.count("observe-atomic") > 30, seen[:5]
def test_rootless_taps_hit_the_centre(S):
    """Without root the taps go another way (MuMu's own channel): same points, no variation for GolemSmash."""
    from rootless.ipc_touch import IpcTouch
    t = object.__new__(IpcTouch); t.geometry = b.Geometry(); t.dry_run = False; t._human = None; t._client = object(); t._emit_touch_overlay = lambda *a: None; t.log = []; t.pause_ms = 12; t.timing = 0; hits = []
    import threading; t.gesture_lock = threading.RLock()
    with patch.object(IpcTouch, "_tap", lambda self, x, y: hits.append((x, y))), patch.object(IpcTouch, "_hold", lambda self, point, ms: hits.append(tuple(point))), patch.object(IpcTouch, "tap", lambda self, x, y: hits.append((x, y))), patch.object(IpcTouch, "raw_tap", lambda self, x, y: hits.append((x, y))), patch.object(IpcTouch, "_swipe", lambda *a: 1 / 0), patch.object(time, "sleep", lambda s: None):
        for owner in (0, 1):
            for col in range(18):
                for row in range(32): del hits[:]; t.play(owner, 1, col, row, use_swipe=False); assert tuple(map(tuple, hits)) == (tuple(t.geometry.card_point(1)), tuple(t.geometry.arena_point(col, row, owner))), (hits, col, row)
if __name__ == "__main__":
    assert MODEL and MODEL.is_file(), "give the path of the GolemSmash model"; S = b._load_model(MODEL, "cpu"); T = [(k, v) for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]; bad = 0; t0 = time.time()
    for k, v in T:
        try: v(S); print("ok  ", k)
        except Exception as e: bad += 1; print("FAIL", k, type(e).__name__, str(e)[:300])
    print(f"{len(T) - bad} of {len(T)} passed in {time.time() - t0:.0f} s"); sys.exit(bool(bad))
