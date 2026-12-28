"""Unit and integration tests for enriched replays.db capture and opt-in telemetry upload."""
from __future__ import annotations

import gzip
import json
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path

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

                # Second call should find 0 pending matches
                res2 = telemetry_uploader.upload_pending(db_path, url, pace_s=0)
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["total"], 0)

                index_lines = (srv_dir / "index.jsonl").read_text("utf-8").splitlines()
                self.assertEqual(len(index_lines), 1)
                idx = json.loads(index_lines[0])
                self.assertEqual(idx["mode"], "Ultimate Champion")
                self.assertEqual((idx["medals0"], idx["medals1"]), (1796, 1794))
                self.assertEqual(idx["recorded_by"], "ai:planc.pt")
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

    def test_infers_public_checkpoint_for_legacy_ai_match(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy_ai.db"
            # Legacy AI match with public catalog filename but NULL checkpoint_sha256
            rec1 = TickRecorder(db_path)
            rec1.add({"ok": True, "tick": 50, "crownsRaw": [1, 0], "players": [], "commands": [], "objects": []})
            mid1 = rec1.finish(game="cr", arena="Arena_L10", recorded_side=0, recorded_by="ai:v7_upd_300.pt", winner=0)
            # Legacy AI match with private/unknown filename and NULL checkpoint_sha256 -> must still be skipped
            rec2 = TickRecorder(db_path)
            rec2.add({"ok": True, "tick": 60, "crownsRaw": [0, 1], "players": [], "commands": [], "objects": []})
            mid2 = rec2.finish(game="cr", arena="Arena_L10", recorded_side=0, recorded_by="ai:my_private_model.pt", winner=1)
            self.assertEqual((mid1, mid2), (1, 2))

            srv_dir = Path(td) / "srv_data"
            srv = create_server("127.0.0.1", 0, srv_dir)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                res = telemetry_uploader.upload_pending(db_path, f"http://127.0.0.1:{port}/v1/replays", pace_s=0)
                self.assertTrue(res["ok"])
                self.assertEqual(res["uploaded"], [1])
                self.assertEqual(res["skipped"], [2])
                saved_gz = list((srv_dir / "matches").glob("*.json.gz"))
                self.assertEqual(len(saved_gz), 1)
                full = json.loads(gzip.decompress(saved_gz[0].read_bytes()).decode("utf-8"))
                self.assertEqual(
                    full["match"]["checkpoint_sha256"],
                    "8c1da4ec171a65178de97de8ede12ed700844dafec3ca6af14d22dc60c38e3ba",
                )
                self.assertEqual(full["match"]["checkpoint_inferred"], 1)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
