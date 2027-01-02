"""Unit and integration tests for enriched replays.db capture and opt-in telemetry upload."""
from __future__ import annotations

import gzip
import io
import json
import os
import re
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = AGENT_DIR.parent
sys.path.insert(0, str(AGENT_DIR))
sys.path.insert(0, str(ROOT_DIR))

import recordings  # noqa: E402
import telemetry_uploader  # noqa: E402
from rootless.rich_view import RichView  # noqa: E402
from telemetry_server.server import create_server  # noqa: E402
from tick_recorder import TickRecorder, connect, mode_of  # noqa: E402


class _FakeProc:
    def __init__(self, mem: dict[int, bytes], libg_base: int = 0x10000000) -> None:
        self._mem = mem
        self.libg_base = libg_base

    def is_game_ptr(self, ptr: int) -> bool:
        return self.libg_base <= ptr < self.libg_base + 0x4000000

    def read_va(self, addr: int, size: int) -> bytes | None:
        for base, buf in self._mem.items():
            if base <= addr and addr + size <= base + len(buf):
                off = addr - base
                return buf[off:off + size]
        return None


class _FakeReader:
    def __init__(self, proc: _FakeProc) -> None:
        self.proc = proc


def _sc_string(text: str, str_addr: int) -> tuple[bytes, dict[int, bytes]]:
    raw = text.encode("utf-8")
    if len(raw) < 8:
        head = struct.pack("<II", 0, len(raw)) + raw.ljust(8, b"\x00")
        return head, {}
    head = struct.pack("<IIQ", 0, len(raw), str_addr)
    return head, {str_addr: raw}


class TestReplayTelemetry(unittest.TestCase):
    def test_rich_view_reads_uc_medals_and_game_mode(self) -> None:
        libg = 0x10000000
        manager = 0x20000000
        world = 0x20010000
        holder = 0x20020000
        gm_obj = 0x20030000
        tpl_obj = 0x20040000
        info0 = 0x20050000
        info1 = 0x20060000

        key0 = struct.pack("<II", 23, 1987591)
        key1 = struct.pack("<II", 39, 5909114)

        mgr_buf = bytearray(0x100)
        struct.pack_into("<Q", mgr_buf, 0xA8, world)
        struct.pack_into("<Q", mgr_buf, 0xD8, info0)
        struct.pack_into("<Q", mgr_buf, 0xE0, info1)

        world_buf = bytearray(0x200)
        struct.pack_into("<Q", world_buf, 0x1B0, holder)

        holder_buf = bytearray(0x50)
        struct.pack_into("<Q", holder_buf, 0x18, gm_obj)
        struct.pack_into("<Q", holder_buf, 0x38, tpl_obj)

        gm_head, gm_extra = _sc_string("Ranked1v1_NewArena", 0x20070000)
        gm_buf = bytearray(0x50)
        struct.pack_into("<Q", gm_buf, 0x0, libg + 0x1C8FA60)
        gm_buf[0x28:0x38] = gm_head
        struct.pack_into("<I", gm_buf, 0x44, 72000450)

        tpl_head, tpl_extra = _sc_string("Template_48_Ranked10", 0x20071000)
        tpl_buf = bytearray(0x50)
        struct.pack_into("<Q", tpl_buf, 0x0, libg + 0x1C90000)
        tpl_buf[0x28:0x38] = tpl_head
        struct.pack_into("<I", tpl_buf, 0x44, 128001035)

        i0_buf = bytearray(0x1E0)
        i0_buf[0x18:0x20] = key0
        struct.pack_into("<i", i0_buf, 0x88, 10000)
        struct.pack_into("<i", i0_buf, 0x1D0, 3043)

        i1_buf = bytearray(0x1E0)
        i1_buf[0x18:0x20] = key1
        struct.pack_into("<i", i1_buf, 0x88, 12038)
        struct.pack_into("<i", i1_buf, 0x1D0, 3135)

        mem = {
            manager: bytes(mgr_buf),
            world: bytes(world_buf),
            holder: bytes(holder_buf),
            gm_obj: bytes(gm_buf),
            tpl_obj: bytes(tpl_buf),
            info0: bytes(i0_buf),
            info1: bytes(i1_buf),
            **gm_extra,
            **tpl_extra,
        }
        rv = RichView(_FakeReader(_FakeProc(mem, libg)))
        trophies, medals = rv._player_ratings(manager, [key0, key1])
        self.assertEqual(trophies, [10000, 12038])
        self.assertEqual(medals, [3043, 3135])

        gm = rv.game_mode_info(manager)
        self.assertEqual(gm["game_mode"], "Ranked1v1_NewArena")
        self.assertEqual(gm["game_mode_gid"], 72000450)
        self.assertEqual(gm["mode_template"], "Template_48_Ranked10")
        self.assertEqual(gm["mode_template_gid"], 128001035)

    def test_rich_view_reads_arena1_by_gid(self) -> None:
        libg = 0x10000000
        manager = 0x20000000
        world = 0x20010000
        arena_obj = 0x20030000

        mgr_buf = bytearray(0x100)
        struct.pack_into("<Q", mgr_buf, 0xA8, world)

        world_buf = bytearray(0x200)
        struct.pack_into("<Q", world_buf, 0x28, arena_obj)

        ar_head, ar_extra = _sc_string("Arena1", 0x20070000)
        ar_buf = bytearray(0x50)
        struct.pack_into("<Q", ar_buf, 0x0, libg + 0x1C8FA60)
        ar_buf[0x28:0x38] = ar_head
        struct.pack_into("<I", ar_buf, 0x44, 54000001)

        mem = {manager: bytes(mgr_buf), world: bytes(world_buf), arena_obj: bytes(ar_buf), **ar_extra}
        rv = RichView(_FakeReader(_FakeProc(mem, libg)))
        refs = rv.arena(manager)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["name"], "Arena1")
        self.assertEqual(refs[0]["gid"], 54000001)

    def test_mode_classification(self) -> None:
        self.assertEqual(mode_of("Arena_fightholidayspirit", "Ranked1v1_NewArena", "Template_48_Ranked10"), "Ultimate Champion")
        self.assertEqual(mode_of("Arena_fightholidayspirit", "Ranked1v1_NewArena", "Template_48_Ranked5"), "Path of Legends")
        self.assertEqual(mode_of("Arena_L15", "Ladder", None), "Trophy Road")
        self.assertEqual(mode_of("Arena1", None, None), "Trophy Road")
        self.assertEqual(mode_of("Arena_Legendary", "Challenge", "GrandChallenge_1"), "Grand Challenge")
        self.assertEqual(mode_of("Arena_Legendary", "Challenge", "ClassicChallenge_1"), "Classic Challenge")
        self.assertEqual(mode_of("TrainingCamp", "PvE_Tutorial", None), "Training Camp")
        # Lossless fallbacks for unknown future modes / arenas
        self.assertEqual(mode_of("Arena_FutureEvent2027", None, None), "Arena_FutureEvent2027")
        self.assertEqual(mode_of(None, "SuperDraft_2027", None), "SuperDraft_2027")

    def test_raw_metadata_and_runtime_stats_without_projections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "raw.db"
            rec = TickRecorder(db_path)
            own_deck = [{"cardId": 26000000 + i} for i in range(8)]
            rec.add({
                "ok": True, "tick": 20, "arena": "Arena1", "arenaGid": 54000001,
                "gameMode": "Ladder", "gameModeGid": 72000006,
                "crownsRaw": [0, 0],
                "players": [
                    {"owner": 0, "trophies": 5200, "deck": own_deck},
                    {"owner": 1, "trophies": 5210, "deck": []},
                ],
                "commands": [
                    {"kind": "play", "owner": 1, "tapTick": 20, "cardId": 26000003, "x": 9000, "y": 24000, "playNumber": 1},
                ],
                "objects": [],
            })
            rec.add({
                "ok": True, "tick": 3600, "ended": True, "crownsRaw": [2, 1],
                "players": [
                    {"owner": 0, "trophies": 5200, "deck": own_deck},
                    {"owner": 1, "trophies": 5210, "deck": []},
                ],
                "commands": [],
                "objects": [],
            })
            mid = rec.finish(
                game="cr", arena=None, recorded_side=0, recorded_by="ai:v7_upd_300.pt",
                winner=0, model_bridge="Light V4", game_version="172612006", abi="x86_64",
                reader="rootless", app_version="1.5.1", terminated=True,
                sampling_mode="hybrid", confirmed_plays=18, failed_plays=1,
                avg_elixir=5.4, inference_ms_median=12.5, obs_ms_median=22.1, humanized_touch=True,
            )
            self.assertEqual(mid, 1)

            db = recordings.open_db(db_path)
            m = recordings.matches(db)[0]
            db.close()
            self.assertEqual(m["arena"], "Arena1")
            self.assertEqual(m["arena_gid"], 54000001)
            self.assertEqual(m["game_mode_gid"], 72000006)
            self.assertEqual(m["terminated"], 1)
            self.assertEqual(m["model_bridge"], "Light V4")
            self.assertEqual((m["game_version"], m["abi"], m["reader"], m["app_version"]),
                             ("172612006", "x86_64", "rootless", "1.5.1"))
            self.assertEqual((m["sampling_mode"], m["confirmed_plays"], m["failed_plays"], m["avg_elixir"]),
                             ("hybrid", 18, 1, 5.4))
            self.assertEqual((m["inference_ms_median"], m["obs_ms_median"], m["humanized_touch"]),
                             (12.5, 22.1, 1))
            # Derived projections are intentionally omitted from matches schema
            for removed in ("king_level0", "tower_troop0", "avg_card_level0", "final_tower_hp0", "joined_late"):
                self.assertNotIn(removed, m)

    def test_tick_recorder_and_telemetry_upload_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "replays.db"
            rec = TickRecorder(db_path)
            own_deck = [{"cardId": 26000000 + i} for i in range(8)]
            rec.add({
                "ok": True, "tick": 100,
                "gameMode": "Ranked1v1_NewArena",
                "modeTemplate": "Template_48_Ranked10",
                "crownsRaw": [1, 0],
                "players": [
                    {"owner": 0, "trophies": 14000, "medals": 1796, "deck": own_deck, "accountId": 999},
                    {"owner": 1, "trophies": 14000, "medals": 1794, "deck": []},
                ],
                "commands": [
                    {"kind": "play", "owner": 1, "tapTick": 100, "cardId": 26000021, "x": 9000, "y": 24000, "playNumber": 1},
                    {"kind": "play", "owner": 1, "tapTick": 120, "cardId": 28000011, "x": 9000, "y": 16000, "playNumber": 2},
                ],
                "objects": [],
            })
            rec.add({
                "ok": True, "tick": 120,
                "crownsRaw": [1, 0],
                "players": [
                    {"owner": 0, "trophies": 14000, "medals": 1796, "deck": own_deck},
                    {"owner": 1, "trophies": 14000, "medals": 1794, "deck": []},
                ],
                "commands": [],
                "objects": [],
            })
            mid = rec.finish(
                game="cr", arena="Arena_fightholidayspirit", recorded_side=0,
                recorded_by="ai:planc.pt", winner=0,
                checkpoint_sha256="a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3",
            )
            self.assertEqual(mid, 1)

            # Also record a private/unrecognized AI model match that must NOT be uploaded
            rec2 = TickRecorder(db_path)
            rec2.add({
                "ok": True, "tick": 50, "crownsRaw": [0, 0],
                "players": [{"owner": 0, "deck": own_deck}, {"owner": 1, "deck": []}],
                "commands": [], "objects": [],
            })
            mid2 = rec2.finish(
                game="cr", arena="Arena_L10", recorded_side=0,
                recorded_by="ai:my_secret_model.pt", winner=0,
                checkpoint_sha256="0" * 64,
            )
            self.assertEqual(mid2, 2)

            db = recordings.open_db(db_path)
            rows = recordings.matches(db)
            db.close()
            self.assertEqual(len(rows), 2)
            m = rows[0]
            self.assertEqual(m["mode"], "Ultimate Champion")
            self.assertEqual(m["game_mode"], "Ranked1v1_NewArena")
            self.assertEqual(m["mode_template"], "Template_48_Ranked10")
            self.assertEqual((m["trophies0"], m["trophies1"]), (14000, 14000))
            self.assertEqual((m["medals0"], m["medals1"]), (1796, 1794))
            self.assertEqual((m["deck0_complete"], m["deck1_complete"]), (1, 0))
            self.assertEqual(len(json.loads(m["deck1"])), 2)
            self.assertEqual(m["checkpoint_sha256"], "a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3")
            self.assertIsNone(m["uploaded_at"])

            # Start local telemetry server and upload pending matches
            srv_dir = Path(td) / "srv_data"
            self.enterContext(mock.patch.object(telemetry_uploader, "MIN_FRAMES", 1))
            srv = create_server("127.0.0.1", 0, srv_dir)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                url = f"http://127.0.0.1:{port}/v1/replays"
                res1 = telemetry_uploader.upload_pending(db_path, url, pace_s=0)
                self.assertTrue(res1["ok"])
                self.assertEqual(res1["uploaded"], [1])
                self.assertEqual(res1["skipped"], [2])

                # Second call: nothing new to send; the private one is looked at again, never sent
                res2 = telemetry_uploader.upload_pending(db_path, url, pace_s=0)
                self.assertTrue(res2["ok"])
                self.assertEqual((res2["uploaded"], res2["skipped"]), ([], [2]))

                index_lines = (srv_dir / "index.jsonl").read_text("utf-8").splitlines()
                self.assertEqual(len(index_lines), 1)
                idx = json.loads(index_lines[0])
                self.assertEqual(idx["mode"], "Ultimate Champion")
                self.assertEqual((idx["medals0"], idx["medals1"]), (1796, 1794))
                self.assertEqual(idx["recorded_by"], "ai:PlanC-EntityV2-106780410.pt")   # catalog name, not the local file
                self.assertTrue(idx["has_frames"])
                self.assertNotIn("received_at_utc", idx)
                self.assertEqual(len(idx["received_on"]), 10)

                saved_gz = list((srv_dir / "matches").glob("*.json.gz"))
                self.assertEqual(len(saved_gz), 1)
                full = json.loads(gzip.decompress(saved_gz[0].read_bytes()).decode("utf-8"))
                self.assertEqual(len(full["plays"]), 2)
                self.assertNotIn("sent_at_utc", full)
                self.assertNotIn("uploaded_at", full["match"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_auto_migrates_legacy_replays_db(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            con = sqlite3.connect(str(db_path))
            con.executescript("""
                CREATE TABLE matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, format TEXT NOT NULL, recorded_on TEXT NOT NULL,
                    game TEXT, arena TEXT, recorded_side INTEGER, recorded_by TEXT,
                    deck0 TEXT, deck1 TEXT, winner INTEGER, crowns0 INTEGER, crowns1 INTEGER,
                    first_tick INTEGER, last_tick INTEGER, frames INTEGER, missing_ticks INTEGER, plays INTEGER
                );
                CREATE TABLE plays (
                    match_id INTEGER NOT NULL, side INTEGER NOT NULL, kind TEXT NOT NULL,
                    tap_tick INTEGER NOT NULL, land_tick INTEGER, card_id INTEGER, card_name TEXT,
                    deck_card_id INTEGER, deck_slot INTEGER, card_parameter INTEGER, x INTEGER, y INTEGER,
                    play_number INTEGER, source_object_id INTEGER
                );
                CREATE TABLE frames (match_id INTEGER PRIMARY KEY, encoding TEXT NOT NULL, data BLOB NOT NULL);
                INSERT INTO matches (format, recorded_on, game, arena, recorded_side, recorded_by, winner)
                VALUES ('light-ticks.v1', '2026-12-01', 'cr', 'Arena_L5', 0, 'human', 0);
            """)
            con.commit()
            con.close()

            db = connect(db_path)
            cols = {r[1] for r in db.execute("PRAGMA table_info(matches)")}
            db.close()
            for col in ("game_mode", "mode_template", "medals0", "medals1", "deck0_complete", "deck1_complete",
                        "checkpoint_sha256", "uploaded_at"):
                self.assertIn(col, cols)
            self.assertEqual(telemetry_uploader.pending_match_ids(db_path), [1])


PLANC = "a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3"


class TestUploaderSafety(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = self.dir / "replays.db"
        self.models = self.dir / "modele"
        self.models.mkdir()
        self.page = b'{"ok": true}'
        telemetry_uploader._REMOTE_MODELS_CACHE.clear()

    def battle(self, by: str, sha: str | None = None, frames: int = 30, extra: str = "") -> int:
        db = connect(self.db)
        with db:
            mid = db.execute("INSERT INTO matches (format, recorded_on, game, recorded_side, recorded_by, checkpoint_sha256,"
                             " trophies0, trophies1, frames) VALUES ('light-ticks.v1','2026-12-01','cr',0,?,?,9123,9087,?)",
                             (by, sha, frames)).lastrowid
            lines = "".join(json.dumps({"tick": i, "n": mid, "objects": []})[:-1] + extra + "}\n" for i in range(frames))
            db.execute("INSERT INTO frames VALUES (?, 'jsonl+zlib', ?)", (mid, zlib.compress(lines.encode())))
        db.close()
        return int(mid)

    def serve(self, answers: list) -> str:
        """A local server that gives these answers in turn (then 200) and keeps what it received."""
        self.got: list[dict] = []
        test = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.reply(404, {})

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                code, headers = answers.pop(0) if answers else (200, {})
                if code == 200:
                    test.got.append(json.loads(gzip.decompress(body)))
                self.reply(code, headers)

            def reply(self, code: int, headers: dict) -> None:
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                page = test.page if code == 200 else b"{}"
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *a) -> None:
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}/v1/replays"

    def pending(self, url: str, **kw) -> dict:
        return telemetry_uploader.upload_pending(self.db, url, pace_s=0, models_dir=self.models, **kw)

    def test_old_battles_are_sent_with_exact_trophies(self) -> None:
        self.battle("ai:PlanC-EntityV2-106780410.pt")       # catalog name, file gone
        self.battle("human")
        (self.models / "mine.pt").write_bytes(b"a private model")
        os.utime(self.models / "mine.pt", (1_700_000_000,) * 2)
        self.battle("ai:mine.pt")
        self.battle("ai:model.onnx")                          # says nothing about the model
        self.battle("ai:unknown.pt")
        res = self.pending(self.serve([]))
        self.assertEqual((res["uploaded"], res["skipped"]), ([1, 2], [3, 4, 5]))
        m = self.got[0]["match"]
        self.assertEqual((m["checkpoint_sha256"], m["checkpoint_inferred"]), (PLANC, 1))
        self.assertEqual((m["trophies0"], m["trophies1"]), (9123, 9087))
        self.assertNotIn("mine", json.dumps(self.got))

    def test_a_private_model_under_a_public_name_is_not_sent(self) -> None:
        (self.models / "PlanC-EntityV2-106780410.pt").write_bytes(b"something else")
        os.utime(self.models / "PlanC-EntityV2-106780410.pt", (1_700_000_000,) * 2)
        self.battle("ai:PlanC-EntityV2-106780410.pt")
        self.assertEqual(self.pending(self.serve([]))["skipped"], [1])

    def test_the_local_file_name_is_not_sent(self) -> None:
        self.battle("ai:John Smith copy.pt", PLANC)
        self.pending(self.serve([]))
        self.assertEqual(self.got[0]["match"]["recorded_by"], "ai:PlanC-EntityV2-106780410.pt")

    def test_only_listed_columns_are_sent(self) -> None:
        self.battle("human")
        db = connect(self.db)
        with db:
            db.execute("ALTER TABLE matches ADD COLUMN secret TEXT")
            db.execute("UPDATE matches SET secret = 'x'")
        db.close()
        self.pending(self.serve([]))
        self.assertEqual(set(self.got[0]["match"]), set(telemetry_uploader.MATCH_FIELDS))

    def test_frames_with_an_account_field_are_not_sent(self) -> None:
        self.battle("human", extra=', "accountIdLow": 5')
        res = self.pending(self.serve([]))
        self.assertEqual((res["uploaded"], len(res["failed"]), self.got), ([], 1, []))

    def test_too_many_requests_waits_then_sends_everything(self) -> None:
        for _ in range(5):
            self.battle("human")
        url = self.serve([(200, {}), (429, {"Retry-After": "1"}), (429, {"Retry-After": "1"})])
        res = self.pending(url)
        self.assertEqual((res["uploaded"], res["failed"]), ([1, 2, 3, 4, 5], []))

    def test_turning_it_off_stops_the_wait(self) -> None:
        self.battle("human")
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        t0 = time.monotonic()
        res = self.pending(self.serve([(429, {"Retry-After": "60"})]), should_pause=stop.is_set)
        self.assertTrue(res["paused"])
        self.assertLess(time.monotonic() - t0, 5)

    def test_a_dead_server_is_not_asked_for_every_battle(self) -> None:
        for _ in range(10):
            self.battle("human")
        self.assertEqual(len(self.pending(self.serve([(500, {})] * 10))["failed"]), 3)

    def test_redirects_are_not_followed_and_https_is_required(self) -> None:
        self.battle("human")
        other = self.serve([])
        res = self.pending(self.serve([(302, {"Location": other})] * 3))
        self.assertEqual((res["uploaded"], self.got), ([], []))
        for bad in ("http://example.com/v1/replays", "file:///c:/x", "https://a:b@example.com/", "", "ftp://127.0.0.1/"):
            with self.assertRaises(ValueError):
                telemetry_uploader.upload_match(self.db, 1, bad)

    def ids(self) -> list[int]:
        return telemetry_uploader.pending_match_ids(self.db)

    def test_failing_battles_never_block_the_others(self) -> None:
        for _ in range(6):
            self.battle("human")
        url = self.serve([(500, {})] * 3)                      # the three oldest fail, the run ends
        self.assertEqual(len(self.pending(url)["failed"]), 3)
        self.assertEqual(self.ids(), [4, 5, 6, 1, 2, 3])
        self.assertEqual(self.pending(url)["uploaded"], [4, 5, 6, 1, 2, 3])

    def test_a_refused_battle_is_not_sent_at_every_start(self) -> None:
        self.battle("human")
        self.battle("human")
        url = self.serve([(400, {})])
        self.assertEqual((self.pending(url)["uploaded"], self.ids()), ([2], []))
        db = connect(self.db)
        with db:
            db.execute("UPDATE matches SET upload_after = '2026-01-01' WHERE id = 1")
        db.close()
        self.assertEqual(self.ids(), [1])                       # proposed again a month later

    def test_a_closed_or_full_server_is_asked_once(self) -> None:
        for code in (401, 403, 404, 507):
            self.battle("human")
            n = len(self.ids())
            res = self.pending(self.serve([(code, {})] * 9))
            self.assertEqual((len(res["failed"]), len(self.ids()), self.got), (1, n, []), code)

    def test_a_model_file_newer_than_the_battle_proves_nothing(self) -> None:
        (self.models / "PlanC-EntityV2-106780410.pt").write_bytes(b"put there today")
        self.battle("ai:PlanC-EntityV2-106780410.pt")           # played on 2026-12-01
        self.battle("ai:sfnet-standard-free.pt", PLANC)
        os.utime(self.models / "PlanC-EntityV2-106780410.pt", (4_000_000_000,) * 2)
        self.assertEqual(self.pending(self.serve([]))["skipped"], [1, 2])

    def test_infers_public_checkpoint_for_legacy_ai_match(self) -> None:
        """An old battle without a hash gets it from the catalog, a private model stays here."""
        self.battle("ai:v7_upd_300.pt")
        self.battle("ai:private_model.pt")
        self.battle("ai:V7_UPD_300.PT")                         # not the catalog's name: no guess
        res = self.pending(self.serve([]))
        self.assertEqual((res["uploaded"], res["skipped"]), ([1], [2, 3]))
        m = self.got[0]["match"]
        self.assertEqual((m["checkpoint_sha256"][:8], m["checkpoint_inferred"]), ("8c1da4ec", 1))
        self.assertEqual(self.ids(), [2, 3])                    # looked at again later: it may become public

    def server_list(self, answer) -> str:
        """The server's list of public models: `answer()` gives the text, or raises."""
        class Opener:
            def open(self, req, timeout):
                return io.BytesIO(answer().encode())
        self.enterContext(mock.patch.object(telemetry_uploader, "_build_opener", Opener))
        return "https://x.example/v1/replays"

    def test_sfnet_is_never_sent_even_if_the_server_lists_it(self) -> None:
        sf = next(iter(telemetry_uploader.PRIVATE_HASHES))
        url = self.server_list(lambda: json.dumps({"sha256": [sf, "AB" * 32, "z" * 64, 5, None]}))
        allowed = telemetry_uploader.public_model_hashes(url)
        self.assertNotIn(sf, allowed)
        self.assertEqual(allowed - set(telemetry_uploader.catalog_models()), {"ab" * 32})
        allowed = allowed | {sf}
        for by, sha, bridge in (("ai:renamed.pt", sf, "Light V4"), ("ai:renamed.pt", sf.upper(), None), ("ai:SF-Net v2.pt", PLANC, None),
                                ("ai:sf_net.pt", PLANC, None), ("ai:renamed.pt", PLANC, "SF-Net")):
            m = {"recorded_by": by, "checkpoint_sha256": sha, "model_bridge": bridge, "recorded_on": "2026-12-01"}
            self.assertFalse(telemetry_uploader.is_public_model_match(m, allowed, self.models), m)
        self.assertTrue(telemetry_uploader.is_public_model_match({"recorded_by": "ai:renamed.pt", "checkpoint_sha256": PLANC}, allowed))
        self.battle("ai:renamed.pt", PLANC)
        db = connect(self.db)
        with db:
            db.execute("UPDATE matches SET model_bridge = 'SF-Net'")
        db.close()
        self.assertEqual(telemetry_uploader.upload_match(self.db, 1, url, allowed_hashes=allowed)["skipped"], "private_model")

    def test_a_model_the_server_knows_is_sent_and_a_silent_server_is_asked_again_soon(self) -> None:
        new = "cd" * 32
        answers = [OSError("down"), json.dumps({"sha256": [new]}), OSError("down"), "<html>", '{"sha256": null}']

        def answer() -> str:
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        url = self.server_list(answer)
        clock = [1000.0]
        self.enterContext(mock.patch.object(telemetry_uploader.time, "monotonic", lambda: clock[0]))
        known = lambda: new in telemetry_uploader.public_model_hashes(url)  # noqa: E731
        self.assertEqual((known(), known(), len(answers)), (False, False, 4))
        clock[0] += 301
        self.assertEqual((known(), known(), len(answers)), (True, True, 3))
        for left in (2, 1, 0):                                  # no usable answer: the last list stays
            clock[0] += 3601
            self.assertEqual((known(), len(answers)), (True, left))

    def test_the_code_of_a_server_is_not_in_the_repository(self) -> None:
        # 1.6.5 sends to the server of 1.6.4, whose code is not Light AI's to publish
        self.assertFalse((ROOT_DIR / "telemetry_server" / "cloudflare_worker").exists())
        self.assertTrue(telemetry_uploader.catalog_models() and telemetry_uploader.PRIVATE_HASHES)

    def test_switched_off_at_the_last_moment(self) -> None:
        self.battle("human")
        url = self.serve([])
        with self.assertRaises(telemetry_uploader.Stopped):
            telemetry_uploader.upload_match(self.db, 1, url, allowed=lambda: False)
        self.assertEqual((self.got, self.ids()), ([], [1]))
        telemetry_uploader.upload_match(self.db, 1, url, allowed=lambda: True)
        self.assertEqual(telemetry_uploader.upload_match(self.db, 1, url)["skipped"], "already_sent")
        self.assertEqual(len(self.got), 1)

    def test_long_battles_get_more_time(self) -> None:
        seen = []

        class Opener:
            def open(self, req, timeout):
                seen.append(timeout)
                raise OSError("stop here")
        with mock.patch.object(telemetry_uploader, "_build_opener", Opener):
            for blob in ("", os.urandom(700_000).hex()):
                with self.assertRaises(OSError):
                    telemetry_uploader._post_gzip_json("https://x.example/", {"a": blob})
        self.assertEqual(seen[0], 20.0)
        self.assertGreater(seen[1], 25.0)

    def test_two_programs_upgrade_an_old_file_together(self) -> None:
        for turn in range(5):
            path = self.dir / f"old{turn}.db"
            con = sqlite3.connect(str(path))
            con.executescript("CREATE TABLE matches (id INTEGER PRIMARY KEY, format TEXT, recorded_on TEXT);"
                              "CREATE TABLE plays (match_id INTEGER, side INTEGER, tap_tick INTEGER);")
            con.close()
            errors, gate = [], threading.Barrier(6)

            def go() -> None:
                gate.wait()
                try:
                    connect(path).close()
                except Exception as err:
                    errors.append(err)
            ts = [threading.Thread(target=go) for _ in range(6)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(errors, [])

    def test_short_battles_stay_here(self) -> None:
        self.battle("human", frames=11)
        self.assertEqual(self.pending(self.serve([]))["skipped"], [1])

    def test_the_bridge_obeys_the_switch(self) -> None:
        prefs = self.dir / "launcher_prefs.json"
        self.assertTrue(telemetry_uploader.still_allowed(prefs))
        for text, want in (('{"app": {"telemetry": true}}', True), ('{"app": {"telemetry": false}}', False), ('{"app"', False), ("[]", False),
                           ('{"app": {}}', False)):
            prefs.write_text(text, "utf-8")
            self.assertIs(telemetry_uploader.still_allowed(prefs), want)
        prefs.write_text('{"app": {"telemetry": true, "telemetry_host": "a.example"}}', "utf-8")      # a yes for one server only
        self.assertTrue(telemetry_uploader.still_allowed(prefs, "https://a.example/v1/replays"))
        self.assertFalse(telemetry_uploader.still_allowed(prefs, "https://b.example/v1/replays"))
        prefs.write_text('{"app": {"telemetry": true}}', "utf-8")                                   # a yes of before 1.6.5
        self.assertFalse(telemetry_uploader.still_allowed(prefs, "https://a.example/v1/replays"))
        self.assertTrue(telemetry_uploader.still_allowed(prefs, f"https://{telemetry_uploader.FIRST_HOST}/v1/replays"))      # given for that one
        self.assertNotIn("LIGHT_TELEMETRY_URL", (AGENT_DIR / "light_bridge.py").read_text("utf-8"))

    def test_only_the_server_can_say_sent(self) -> None:
        """A parked page or a wrong address answers 200 too: the battle stays to be sent."""
        self.battle("human")
        for self.page in (b"<html>parked</html>", b"", b'{"ok": false}', b"[]"):
            res = telemetry_uploader.upload_pending(self.db, self.serve([]), pace_s=0)
            self.assertEqual((res["uploaded"], len(res["failed"])), ([], 1))
            self.assertEqual(telemetry_uploader.pending_match_ids(self.db), [1])

    def test_sfnet_label_on_a_human_battle_stays_here(self) -> None:
        sfnet = next(iter(telemetry_uploader.PRIVATE_HASHES))
        for m in ({"recorded_by": "human", "model_bridge": "SF-Net"}, {"recorded_by": "human", "checkpoint_sha256": sfnet}):
            self.assertFalse(telemetry_uploader.is_public_model_match(m, set()))
        self.assertTrue(telemetry_uploader.is_public_model_match({"recorded_by": "human"}, set()))

    def test_off_means_no_request_at_all(self) -> None:
        self.battle("human")
        with mock.patch.object(telemetry_uploader, "_build_opener", side_effect=AssertionError("asked the server")):
            with self.assertRaises(telemetry_uploader.Stopped):
                telemetry_uploader.upload_match(self.db, 1, "http://127.0.0.1:9/v1/replays", allowed=lambda: False)


class RootReaderInfo(unittest.TestCase):
    """What the reader with root answers to battle-info, measured in a live battle on 2026-12-29."""
    REFS = [{"root": "manager", "off": 168, "sub": 136, "name": "\0" * 8, "gid": 0},
            {"root": "manager", "off": 168, "sub": 184, "name": "PvP_champion", "gid": 15000013},
            {"root": "manager", "off": 168, "sub": 208, "name": "Arena_L10", "gid": 54000031},
            {"root": "world", "off": 432, "sub": 24, "name": "Ladder", "gid": 72000006}]

    def test_game_mode(self):
        import light_bridge as b
        self.assertEqual(b.game_mode_of_refs(self.REFS), {"game_mode": "Ladder", "game_mode_gid": 72000006})
        self.assertEqual(b.game_mode_of_refs([*self.REFS, {"root": "world", "off": 432, "sub": 56, "name": "Template_48", "gid": 7}])["mode_template"], "Template_48")
        self.assertEqual(b.game_mode_of_refs([{"root": "world", "off": 432, "sub": 24, "name": "\0" * 8, "gid": 0}]), {})
        self.assertEqual(b.game_mode_of_refs(None), {})

    def test_installed_version(self):
        import light_bridge as b
        from types import SimpleNamespace as NS
        with mock.patch.object(b.subprocess, "run", return_value=NS(stdout=b"  versionCode=172612006 minSdk=32")):
            self.assertEqual(b.installed_version("adb", "s", "p"), "172612006")
        with mock.patch.object(b.subprocess, "run", return_value=NS(stdout=b"Unable to find package")):
            self.assertIsNone(b.installed_version("adb", "s", "p"))
        with mock.patch.object(b.subprocess, "run", side_effect=OSError):
            self.assertIsNone(b.installed_version("adb", "s", "p"))


class DeckNames(unittest.TestCase):
    def test_cards_of_a_full_deck_have_their_names(self):
        ids = [26000000 + i for i in range(8)]
        with tempfile.TemporaryDirectory() as td:
            rec = TickRecorder(Path(td) / "r.db")
            for t in (100, 105):
                rec.add({"ok": True, "tick": t, "players": [{"owner": 0, "deck": [{"cardId": i, "cost": 3} for i in ids]}]})
            mid = rec.finish(game="cr", arena=None, recorded_side=0, recorded_by="human", winner=0)
            db = connect(Path(td) / "r.db")
            deck = json.loads(db.execute("SELECT deck0 FROM matches WHERE id = ?", (mid,)).fetchone()[0])
            db.close()
        self.assertEqual([c["cardId"] for c in deck], ids)
        self.assertTrue(all(c["name"] and c["cost"] == 3 for c in deck), deck)
        self.assertEqual(deck[0]["name"], "Knight")


class ModelBridgeName(unittest.TestCase):
    def test_each_model_keeps_its_own_name(self):
        import light_bridge
        from types import SimpleNamespace as NS
        import mastermind_adapter
        import golemsmash_adapter
        name = light_bridge.model_bridge_name
        self.assertTrue(mastermind_adapter.MastermindLoaded.is_golemsmash and mastermind_adapter.MastermindLoaded.is_mastermind)
        self.assertEqual(name(mastermind_adapter.MastermindLoaded), "Mastermind")      # was recorded as GolemSmash
        self.assertEqual(name(golemsmash_adapter.GolemSmashLoaded), "GolemSmash")
        for mark, want in (("is_sfnet", "SF-Net"), ("is_buttercup", "Buttercup"), ("is_planc", "Plan C"), ("is_cr_rl", "cr-rl")):
            self.assertEqual(name(NS(**{mark: True})), want)
        self.assertEqual(name(NS()), "Light V4")


if __name__ == "__main__":
    unittest.main()
