"""Tests du mode Rootless sans MuMu : reconnexion, choix de l'instance, toucher rate, arret."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import light_bridge as B  # noqa: E402
from rootless import ipc_touch, rootless_probe as rp  # noqa: E402


class _Proc:
    def __init__(self, alive): self.alive = alive
    def verify_alive(self): return self.alive


class _Reader:
    own = 0

    def __init__(self, alive=True, error="Expected exactly two current kings, saw 0"):
        self.proc, self.error, self.closed = _Proc(alive), error, False

    def discover(self, deadline=None): raise ValueError(self.error)
    def close(self): self.closed = True


def _probe(reader):
    with mock.patch.object(rp.RootlessProbe, "_attach"):
        probe = rp.RootlessProbe()
    probe._reader, probe._phys, probe._attach = reader, mock.Mock(), lambda: None
    return probe


class DuelDeckTests(unittest.TestCase):
    """A duel keeps four decks in one list, the one being played first (seen live, 2026-12-25)."""

    ACTIVE = [26000001, 26000018, 26000023, 26000047, 26000064, 28000004, 28000015, 28000018]
    OTHER = [26000040, 26000012, 26000074, 26000034, 26000044, 26000056, 27000002, 28000001]

    def world(self, count, cap, cards):
        import struct
        from rootless import pc_memory as M
        mem = FakeMemory()
        reader = M.PCMemoryReader.__new__(M.PCMemoryReader)
        reader.proc, reader.game_version = mem, 172612006
        offs = reader._offsets()
        reader._read_vector = lambda *a, **k: None
        w, deck, slots, hand = 0x2000000, 0x3000000, 0x4000000, 0x5000000
        kings = (0x6000000, 0x7000000)
        mem.put(w, 0x200, _E0=("Q", kings[0]), _E8=("Q", kings[1]), _88=("Q", deck), _90=("Q", deck),
                _19C=("I", 300), _1A8=("I", 3980))
        for side, king in enumerate(kings):
            block = bytearray(max(offs["entity_head_bytes"], offs["player_read_bytes"]) + 0x400)
            struct.pack_into("<Q", block, 0, mem.libg_base + 0x100)
            for off, value in ((offs["entity_side_off"], side), (offs["entity_x_off"], 9000),
                               (offs["entity_y_off"], (3000, 29000)[side])):
                struct.pack_into("<I", block, off, value)
            struct.pack_into("<QII", block, offs["player_hand_ptr_off"], hand, 4, 4)
            mem.blocks[king] = bytes(block)
        mem.blocks[hand] = struct.pack("<4I", 4, 5, 0, 3)
        mem.put(deck, 0x40, _20=("Q", slots), _28=("I", cap), _2C=("I", count))
        pointers = []
        for i, card in enumerate(cards):
            slot, data = 0x8000000 + i * 0x1000, 0x9000000 + i * 0x1000
            mem.put(slot, 0x40, _10=("Q", data))
            block = bytearray(0x800)
            struct.pack_into("<Q", block, 0, mem.libg_base + 0x200)
            struct.pack_into("<I", block, offs["card_id_off"], card)
            mem.blocks[data] = bytes(block)
            pointers.append(slot)
        pointers += [0] * (count - len(pointers))
        mem.blocks[slots] = struct.pack(f"<{count}Q", *pointers)
        rows = []
        self.assertTrue(reader._read_world(w, 1, rows))
        return rows[0]

    def test_the_deck_of_the_round_is_read(self):
        row = self.world(32, 32, self.ACTIVE + self.ACTIVE + self.OTHER)
        self.assertEqual([c["card_id"] for c in row["deck"]], self.ACTIVE)
        self.assertEqual(row["hand_slots"], [4, 5, 0, 3])
        self.assertEqual(row["duel"], {"start": 3980, "wait": 300})

    def test_every_round_starts_at_zero(self):
        """Values read in a live duel: ticks 4402, 4484 and 4653 showed 2:54, 2:50 and 2:42 on screen."""
        from rootless.rootless_probe import duel_clock
        for tick, shown in ((4402, 174), (4484, 170), (4653, 162)):
            c = duel_clock({"start": 3980, "wait": 300}, tick)
            self.assertEqual((c["round"], c["pause"]), (3980, False))
            self.assertLess(abs(180 - (tick - c["base"]) / 20 - shown), 1.0)
        self.assertEqual(duel_clock({"start": 0, "wait": 300}, 1812)["base"], 300)
        for start, wait, tick in ((3980, 75, 4055), (3980, 298, 4278), (0, 0, 3964), (0, 40, 40)):
            self.assertTrue(duel_clock({"start": start, "wait": wait}, tick)["pause"])        # deck being chosen
        self.assertEqual(duel_clock(None, 1812), {"round": None, "base": 0, "pause": False})

    def test_a_normal_battle_is_unchanged(self):
        self.assertEqual([c["card_id"] for c in self.world(8, 8, self.OTHER)["deck"]], self.OTHER)
        self.assertNotIn("deck", self.world(9, 16, self.OTHER))
        self.assertNotIn("duel", self.world(8, 8, self.OTHER))


class ProbeTests(unittest.TestCase):
    def test_reader_is_kept_while_in_the_menu(self):
        reader = _Reader()
        probe = _probe(reader)
        self.assertIsNone(probe._ensure_state_addr())
        self.assertIs(probe._reader, reader)

    def test_dead_game_closes_reader_and_memory_handle(self):
        reader = _Reader(alive=False)
        probe = _probe(reader)
        phys = probe._phys
        probe._ensure_state_addr()
        self.assertIsNone(probe._reader)
        self.assertTrue(reader.closed)
        phys.close.assert_called_once()

    def test_admin_message(self):
        text = rp.friendly_error(RuntimeError("Could not read MuMu guest RAM. Open Clash Royale ... PID 3: open failed (5)"))
        self.assertIn("administrator", text)

    def _resolve(self, lines, serial, env=None):
        with mock.patch.object(rp, "_ordered_mumu_vm_pids", return_value=list(range(len(lines)))), \
             mock.patch.object(rp, "process_command_line", side_effect=lambda p: lines[p]), \
             mock.patch.dict(os.environ, env or {}):
            return rp.resolve_instance(serial)

    def test_instance(self):
        one, two = "x --comment MuMuPlayerGlobal-12.0-3", "x --comment MuMuPlayerGlobal-12.0-1"
        self.assertEqual(self._resolve([one], "127.0.0.1:16384"), 3)               # seule instance ouverte
        self.assertEqual(self._resolve([one, two], "127.0.0.1:16416"), 1)          # port 16384 + 32
        self.assertEqual(self._resolve([one, two], None, {"LIGHT_MUMU_INSTANCE": "3"}), 3)
        with self.assertRaises(RuntimeError):
            self._resolve([one, two], "127.0.0.1:7555")


class TouchTests(unittest.TestCase):
    def _touch(self):
        with mock.patch.object(ipc_touch.IpcTouch, "_connect_ipc"):
            touch = ipc_touch.IpcTouch(B.Geometry())
        touch._human = None
        touch._client = mock.Mock()
        return touch

    def test_failed_touch_reconnects_instead_of_crashing(self):
        touch = self._touch()
        touch._client.touch_down.side_effect = RuntimeError("rc=1")
        with mock.patch.object(touch, "_connect_ipc") as connect:
            record = touch.play(0, 1, 8, 10, use_swipe=False)
        self.assertGreaterEqual(connect.call_count, 1)
        self.assertTrue(record["failed"])          # never noted as a card that was played

    def test_a_failed_ability_tap_is_reported(self):
        touch = self._touch()
        touch._client.touch_down.side_effect = RuntimeError("rc=1")
        with mock.patch.object(touch, "_connect_ipc"), mock.patch.object(ipc_touch.time, "sleep"):
            self.assertTrue(touch.activate_ability(5, 1).get("failed"))
            touch._human = None
            self.assertTrue(touch.play(0, 1, 8, 10, use_swipe=False).get("failed"))
            self.assertTrue(touch.play(0, 1, 8, 10, use_swipe=True).get("failed"))

    def test_lost_mumu_is_a_clear_bridge_error(self):
        touch = self._touch()
        touch._client.touch_down.side_effect = RuntimeError("rc=1")
        with mock.patch.object(touch, "_connect_ipc", side_effect=RuntimeError("no MuMu")), \
             mock.patch.object(ipc_touch.time, "sleep"), self.assertRaises(B.BridgeError):
            touch.tap(10, 10)


class TapSpeedTests(unittest.TestCase):
    def _touch(self, human):
        with mock.patch.object(ipc_touch.IpcTouch, "_connect_ipc"):
            touch = ipc_touch.IpcTouch(B.Geometry())
        touch._client = mock.Mock()
        if not human:
            touch._human = None
        return touch

    def test_a_card_takes_as_long_as_with_root(self):
        for human in (True, False):
            touch, spent = self._touch(human), []
            for _ in range(30):
                slept = []
                with mock.patch.object(ipc_touch.time, "sleep", side_effect=slept.append), \
                     mock.patch.object(ipc_touch.time, "perf_counter", side_effect=lambda: sum(slept)):
                    record = touch.play(0, 1, 8, 10, use_swipe=False)
                spent.append(sum(slept) * 1000)
                self.assertEqual(record["timing"], 0)
            self.assertLess(sum(spent) / len(spent), 50)
            self.assertGreaterEqual(min(spent), 36)

    def test_lost_cards_slow_the_touches_down(self):
        touch = self._touch(True)
        for confirmed in range(1, 30):
            touch.note_results(confirmed, 1)          # one lost card among many: nothing changes
        self.assertEqual(touch.timing, 0)
        touch.note_results(0, 0)                      # next match
        touch.note_results(1, 1)
        touch.note_results(1, 2)
        self.assertEqual(touch.timing, 1)
        touch.note_results(1, 4)
        touch.note_results(1, 9)
        self.assertEqual(touch.timing, 2)             # never past the old, slowest setting

    def test_the_end_of_a_duel_round_does_not_slow_the_touches(self):
        touch = self._touch(True)
        for _ in range(3):                            # one card refused as each round ends
            touch.note_results(5, 1)
            touch.new_round()
        self.assertEqual(touch.timing, 0)
        touch.note_results(1, 2)                      # real losses still count
        self.assertEqual(touch.timing, 1)

    def test_the_old_setting_can_be_forced(self):
        with mock.patch.dict(ipc_touch.os.environ, {"LIGHT_IPC_TIMING": "safe"}):
            self.assertEqual(self._touch(True).timing, 2)


class ModelTests(unittest.TestCase):
    def test_missing_model(self):
        with self.assertRaises(B.BridgeError):
            B._load_model("does_not_exist.pt", "cpu")


class FakeMemory:
    """Petite memoire simulee : des blocs d'octets ranges par adresse."""

    libg_base = 0x10000000

    def is_game_ptr(self, ptr):
        return self.libg_base <= ptr < self.libg_base + 0x2000000

    def __init__(self):
        self.blocks = {}

    def put(self, addr, size, **fields):
        import struct
        block = bytearray(size)
        for key, (fmt, value) in fields.items():
            struct.pack_into("<" + fmt, block, int(key[1:], 16), value)
        self.blocks[addr] = bytes(block)

    def text(self, addr, size, at, value):
        import struct
        block = bytearray(self.blocks.get(addr, bytes(size)))
        struct.pack_into("<I", block, at + 4, len(value))
        struct.pack_into("<Q", block, at + 8, addr + 0x100000)
        self.blocks[addr], self.blocks[addr + 0x100000] = bytes(block), value.encode()

    def read_va(self, addr, size):
        for start, block in self.blocks.items():
            if start <= addr and addr + size <= start + len(block):
                return block[addr - start:addr - start + size]
        return None


class LastMemoryZoneTest(unittest.TestCase):
    """Android draws the place of the game at random when MuMu starts: it can be next to the stack, in slot 255."""

    def test_game_and_heap_are_found_in_every_zone(self):
        import struct
        from unittest import mock
        from rootless import pc_memory as M
        flags = M.PTE_PRESENT | M.PTE_USER
        for slot in (0, 179, 254, 255):
            pages = {}
            table = lambda gpa, i, entry: pages.__setitem__(gpa, pages.get(gpa, bytes(4096))[:i * 8] + struct.pack("<Q", entry)
                                                            + pages.get(gpa, bytes(4096))[i * 8 + 8:])
            table(0x1000, slot, 0x2000 | flags | M.PTE_RW)
            table(0x2000, 3, 0x3000 | flags | M.PTE_RW)
            table(0x3000, 4, 0x4000 | flags | M.PTE_RW)
            table(0x4000, 5, 0x5000 | flags)                                    # code of the game
            table(0x4000, 9, 0x6000 | flags | M.PTE_RW | M.PTE_NX)              # heap
            phys = mock.Mock(spec=["read_gpa", "regions"], **{"regions.return_value": [(0, 0x10000)]})
            phys.read_gpa.side_effect = lambda gpa, size: pages.get(gpa & ~4095, bytes(4096))[gpa & 4095:][:size]
            proc = M.GuestProcessMemory(phys, 0x1000, mock.Mock())
            code = (slot << 39) | (3 << 30) | (4 << 21) | (5 << 12)
            found = M.LibgInfo(base=code, end=code + 4096, soname="libg.so", build_id=None, exec_ranges=())
            with mock.patch.object(M, "_parse_elf64_info", lambda _p, base: found if base == code else None):
                self.assertEqual(M._find_libg_in_process(proc), found, slot)
            runs = proc.iter_heap_runs()
            self.assertEqual([va for va, _ in runs], [code + 4 * 4096], slot)


class RichViewTest(unittest.TestCase):
    VERSION = 172612006
    HERO, ENEMY, PLAYER = 0x2000000, 0x3000000, 0x4000000

    def setUp(self):
        from types import SimpleNamespace
        from rootless import rich_view as rv
        m = self.mem = FakeMemory()
        shift = self.shift = rv.TABLE_SHIFT[self.VERSION]
        comps, c0, c3, entries, entry, buff = (0x5000000 + i * 0x1000000 for i in range(6))
        m.put(comps, 32, x0=("Q", c0), x18=("Q", c3))
        m.put(c0, 0x2C, x0=("Q", m.libg_base + shift + rv.TARGET_COMP_VT), x8=("Q", self.HERO), x10=("Q", self.ENEMY),
              x20=("i", 2), x24=("i", 1250), x28=("i", 650))
        m.put(c3, 0x38, x0=("Q", m.libg_base + shift + rv.BUFF_COMP_VT), x8=("Q", self.HERO), x18=("Q", entries),
              x20=("i", 4), x24=("i", 1))
        m.put(entries, 8, x0=("Q", entry))
        m.put(entry, 0x70, x8=("i", 1500), x18=("Q", buff), x38=("Q", self.ENEMY))
        m.put(buff, 0x48, x40=("I", 9000005))
        m.text(buff, 0x48, 0x28, "IceWizardSlowDown")
        ctrl, char, ability, action, vec, members, evo, progress = (0x60000000 + i * 0x1000000 for i in range(8))
        m.put(self.PLAYER, 0x420, x410=("Q", ctrl))
        m.put(ctrl, 0xB0, x18=("Q", action), x20=("Q", self.PLAYER), x78=("i", 0), x7c=("i", 0), x80=("i", 1),
              x90=("Q", char), x98=("i", 2), xa0=("Q", vec))
        m.put(char, 0x728, x44=("i", 0), x720=("Q", ability))
        m.put(ability, 0x48)
        m.text(ability, 0x48, 0x28, "Musketeer_hero_Ability")
        m.put(action, 0x48, x40=("i", 77))
        m.put(vec, 0x10, x0=("Q", members), xc=("i", 1))
        m.put(members, 8, x0=("Q", self.HERO))
        self.view = rv.RichView(SimpleNamespace(proc=m, game_version=self.VERSION))
        self.comps = comps

    def row(self, addr, oid, owner, card, comps=0):
        words = [0] * 104
        for off, value in ((0x08, oid), (0x18, comps & 0xFFFFFFFF), (0x1C, comps >> 32), (0x20, 4 if comps else 0),
                           (0x24, 4 if comps else 0), (0x9C, owner), (0xA0, 9000), (0xA4, 12000), (0xD0, card)):
            words[(off - 8) // 4] = value
        return {"address": hex(addr), "vtable_offset": hex(0x1CAC170 + self.shift), "candidate": True, "words": words}

    def build(self):
        deck = [{"card_id": 26000030, "evolution_card_id": 13000030, "evolution_cycles_required": 2,
                 "slot_words": [10, 1]},
                {"card_id": 26000014, "evolution_card_id": 13000014, "evolution_cycles_required": 2,
                 "slot_words": [8, 2]},
                {"card_id": 27000000, "evolution_card_id": 13000096, "evolution_cycles_required": 2,
                 "slot_words": [9, 1]}]
        deck += [{"card_id": 26000001 + i, "evolution_cycles_required": 0} for i in range(5)]
        state = {"rows": [{"kind": "world", "own": 1, "player_address": hex(self.PLAYER), "deck": deck,
                           "evolution_progress": [2, 0, 1, 0, 0, 0, 0, 0]},
                          self.row(self.HERO, 5000010, 1, 26000014, self.comps),
                          self.row(self.ENEMY, 5000011, 0, 26000003)]}
        objects = [{"nativeObjectId": oid, "owner": owner, "cardId": card, "dataGlobalId": 34000001, "x": 9000,
                    "y": 12000, "hp": 700, "maxHp": 700, "shield": 0, "maxShield": 0}
                   for oid, owner, card in ((5000010, 1, 26000014), (5000011, 0, 26000003))]
        players = [{"owner": 1, "deck": [{"deckSlot": i, "cardId": c["card_id"]} for i, c in enumerate(deck)]},
                   {"owner": 0, "deck": []}]
        ordinary = {"ok": True, "tick": 500, "objects": objects, "players": players}
        return ordinary, self.view.build(state, ordinary)

    def test_hero_evolution_target_and_effect(self):
        from native_runner.rich_telemetry_adapter import bind_rich_telemetry
        ordinary, rich = self.build()
        snap = bind_rich_telemetry(ordinary, rich)
        hero = snap.objects_by_native_object_id[5000010]
        self.assertEqual(hero.target_entity_key, (0, -2, 5000011))
        self.assertEqual((hero.attack_sequence_stage, hero.active_effects[0].name, hero.active_effects[0].remaining_ms),
                         (2, "IceWizardSlowDown", 1500))
        ability = snap.players[1].ability_runtime[0]
        self.assertEqual((ability.action_data_name, ability.available, ability.champion_entity_keys),
                         ("Musketeer_hero_Ability", True, ((1, -2, 5000010),)))
        evo = snap.players[1].evolution_runtime
        self.assertEqual([(e.progress, e.ready) for e in evo[:3]], [(2, True), (0, None), (1, False)])

    def test_when_a_unit_hits_next(self):
        hero, enemy = self.build()[0]["objects"]
        self.assertEqual((hero["attackMs"], hero["loadMs"]), (1250, 650))
        self.assertNotIn("attackMs", enemy)                     # nothing readable there: nothing is made up

    def test_only_evolution_slots_count(self):
        from rootless.rich_view import RichView
        deck = [{"card_id": 26000001 + i, "evolution_card_id": 13000001 + i, "evolution_cycles_required": 2,
                 "slot_words": [0, form]} for i, form in enumerate((1, 2, 1, 0, 0, 0, 0, 0))]
        out = RichView._evolutions([2, 5, 0, 7, 0, 0, 0, 0], deck)      # a hero and a plain card never block the rest
        self.assertEqual([(e["evolvable"], e["progress"], e["ready"]) for e in out[:4]],
                         [(True, 2, True), (False, 0, None), (True, 0, False), (False, 0, None)])
        self.assertIsNone(RichView._evolutions([3] + [0] * 7, deck))
        self.assertIsNone(RichView._evolutions(None, deck))

    def battle(self, tick=500, commands=((111, 495, 3), (222, 494, 5)), own=1):
        """A battle in memory: accounts, the queue of cards on their way, ability buttons, trophies and arena."""
        m, base = self.mem, 0x70000000
        manager, world, ours, theirs, queue, items, card, foe_ctrl, foe_vec, foe_members, arena, sheet0, sheet1, foe = (
            base + i * 0x1000000 for i in range(14))
        m.put(world, 0x200, x30=("Q", theirs), x38=("Q", ours), x88=("Q", arena))
        m.put(ours, 8, x0=("Q", 111))
        m.put(theirs, 8, x0=("Q", 222))
        m.put(manager, 0x100, x38=("Q", queue), xa8=("Q", world), xd8=("Q", sheet0), xe0=("Q", sheet1))
        m.put(queue, 0x18, x8=("Q", items), x14=("i", len(commands)))
        m.put(card, 0x48, x44=("i", 28000008))
        m.put(items, 8 * max(1, len(commands)),
              **{f"x{8 * i:x}": ("Q", base + 0x20000000 + i * 0x1000000) for i in range(len(commands))})
        for i, (key, tap, number) in enumerate(commands):
            m.put(base + 0x20000000 + i * 0x1000000, 0x54, x0=("Q", m.libg_base), x10=("i", tap), x14=("Q", key),
                  x2c=("i", 9000), x30=("i", 20000), x38=("Q", card), x48=("I", 2 << 22), x50=("i", number))
        m.put(foe, 0x420, x410=("Q", foe_ctrl))
        m.put(foe_ctrl, 0xB0, x20=("Q", foe), x78=("i", 4200), x80=("i", 1), x98=("i", 8), xa0=("Q", foe_vec))
        m.put(foe_vec, 0x10, x0=("Q", foe_members), xc=("i", 1))
        m.put(foe_members, 8, x0=("Q", self.ENEMY))
        m.put(arena, 0x48, x0=("Q", m.libg_base), x44=("I", 54000010))
        m.text(arena, 0x48, 0x28, "Arena_L8")
        m.put(arena, 0x48, x0=("Q", m.libg_base), x44=("I", 54000010), **self.name_fields(m, arena))
        for sheet, key, trophies in ((sheet0, 222, 8700), (sheet1, 111, 8681)):
            m.put(sheet, 0x98, x18=("Q", key), x88=("i", trophies))
        deck = [{}, {"card_id": 26000014}]
        raw = {"rows": [{"kind": "state", "address": hex(manager)},
                        {"kind": "world", "own": own, "address": hex(world), "deck": deck,
                         "player_address": hex(self.PLAYER), "opp_player_address": hex(foe)},
                        self.row(self.HERO, 5000010, 1, 26000014), self.row(self.ENEMY, 5000011, 0, 26000003)]}
        frame = {"ok": True, "tick": tick, "players": [{"owner": 1}, {"owner": 0}], "commands": [],
                 "objects": [{"nativeObjectId": 5000010}, {"nativeObjectId": 5000011}]}
        return manager, raw, frame

    @staticmethod
    def name_fields(m, addr):
        head = m.read_va(addr, 0x48)
        return {"x28": ("Q", int.from_bytes(head[0x28:0x30], "little")), "x30": ("Q", int.from_bytes(head[0x30:0x38], "little"))}

    def test_cards_of_both_sides_are_read(self):
        _, raw, frame = self.battle()
        self.view.extras(raw, frame)
        self.assertEqual([(c["owner"], c["cardId"], c["deckCardId"], c["deckSlot"], c["playNumber"])
                          for c in frame["commands"]],
                         [(1, 28000008, 26000014, 1, 3), (0, 28000008, 0, 1, 5)])

    def test_an_enemy_card_that_landed_is_kept_a_moment(self):
        """The game drops a card from its queue as it lands: a Zap would be missed by a reading every 5 ticks."""
        def enemy(tick, commands=()):
            _, raw, frame = self.battle(tick, commands)
            self.view.extras(raw, frame)
            return [c["playNumber"] for c in frame["commands"] if c["owner"] == 0]
        self.assertEqual(enemy(500, ((222, 490, 5),)), [5])
        self.assertEqual(enemy(505), [])            # gone before landing: cancelled, never played
        self.assertEqual(enemy(512), [5])
        self.assertEqual(enemy(550), [5])
        self.assertEqual(enemy(551), [])
        self.assertEqual(enemy(560, ((111, 555, 4),)), [])      # ours is never repeated
        self.assertEqual(enemy(700, ((222, 690, 6),)), [6])
        self.assertEqual(enemy(100), [])            # next battle: nothing left of the last one

    def test_trophies_timers_and_arena(self):
        manager, raw, frame = self.battle()
        self.view.extras(raw, frame)
        self.assertEqual([p["trophies"] for p in frame["players"]], [8681, 8700])
        self.assertEqual([t for t in frame["abilityTimers"] if t["owner"] == 0],
                         [{"owner": 0, "buttonState": 8, "remainingCooldownMs": 4200, "remainingCharges": 1,
                           "objectIds": [5000011]}])
        self.assertEqual(B.arena_of_refs(self.view.arena(manager)), "Arena_L8")
        self.assertTrue(all("landTick" in o and "secondaryIndex" in o for o in frame["objects"]))

    def test_no_account_number_leaves_the_reader(self):
        manager, raw, frame = self.battle()
        self.view.extras(raw, frame)
        self.assertNotIn("account", json.dumps([frame, self.view.arena(manager)]).lower())

    def test_enemy_private_state_stays_unknown(self):
        _, rich = self.build()
        self.assertIsNone(rich["players"][0]["abilityRuntime"])
        self.assertIsNone(rich["players"][0]["evolutionRuntime"])

    def test_kind_comes_from_the_table_of_this_version(self):
        """A projectile of a troop card carries the card's number: only its table says it is not a troop."""
        from rootless import rich_view as rv
        for table, card, kind in ((rv.PROJECTILE_VT, 26000007, "projectile"), (rv.AREA_VT, 26000038, "spell"),
                                  (rv.EFFECT_VTS[0], 26000007, "effect"), (rv.CHARACTER_VT, 26000007, "troop"),
                                  (rv.CHARACTER_VT, 27000000, "building"), (rv.KING_VT, -1, "tower-king")):
            row = {**self.row(self.HERO, 4000010, 0, card), "vtable_offset": hex(table + self.shift)}
            obj = {"nativeObjectId": 4000010, "owner": 0, "cardId": card, "dataGlobalId": 10000001, "x": 9000, "y": 12000}
            self.view._object(0, row, obj)
            self.assertEqual(obj["kind"], kind)

    def test_other_game_version_keeps_the_basic_view(self):
        from rootless.rich_view import supported
        self.assertTrue(supported(172612006, "x86_64"))
        self.assertTrue(supported(172701002, "x86_64"))
        self.assertFalse(supported(160635013, "x86_64"))
        self.assertFalse(supported(172612006, "arm64-v8a"))


class RichViewNewBuildTest(RichViewTest):
    """The same view on 17.456.270102, where every table moved."""
    VERSION = 172701002


class DiscoverMumuDirTests(unittest.TestCase):
    def test_prefers_nx_main_over_nx_device_shell_on_custom_drive(self):
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        from rootless import ipc_touch

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "MuMuPlayerGlobal"
            nx_main = root / "nx_main"
            nx_shell = root / "nx_device" / "12.0" / "shell"
            (nx_main / "sdk").mkdir(parents=True)
            (nx_main / "sdk" / "external_renderer_ipc.dll").write_bytes(b"")
            (nx_shell / "sdk").mkdir(parents=True)
            (nx_shell / "sdk" / "external_renderer_ipc.dll").write_bytes(b"")
            dev_exe = nx_shell / "MuMuNxDevice.exe"
            dev_exe.write_bytes(b"")

            fake_run = SimpleNamespace(stdout=f"{dev_exe}\n")
            with mock.patch.dict(os.environ, {}, clear=False), \
                 mock.patch.object(ipc_touch, "DEFAULT_MUMU_DIRS", ()), \
                 mock.patch.object(ipc_touch.subprocess, "run", return_value=fake_run):
                os.environ.pop("LIGHT_MUMU_DIR", None)
                self.assertEqual(ipc_touch.discover_mumu_dir(), nx_main)


if __name__ == "__main__":
    unittest.main()
