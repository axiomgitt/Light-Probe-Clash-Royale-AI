"""Tests du mode Rootless sans MuMu : reconnexion, choix de l'instance, toucher rate, arret."""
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


class RichViewTest(unittest.TestCase):
    HERO, ENEMY, PLAYER = 0x2000000, 0x3000000, 0x4000000

    def setUp(self):
        from types import SimpleNamespace
        from rootless import rich_view as rv
        m = self.mem = FakeMemory()
        comps, c0, c3, entries, entry, buff = (0x5000000 + i * 0x1000000 for i in range(6))
        m.put(comps, 32, x0=("Q", c0), x18=("Q", c3))
        m.put(c0, 0x24, x0=("Q", m.libg_base + rv.TARGET_COMP_VT), x8=("Q", self.HERO), x10=("Q", self.ENEMY),
              x20=("i", 2))
        m.put(c3, 0x38, x0=("Q", m.libg_base + rv.BUFF_COMP_VT), x8=("Q", self.HERO), x18=("Q", entries),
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
        self.view = rv.RichView(SimpleNamespace(proc=m))
        self.comps = comps

    def row(self, addr, oid, owner, card, comps=0):
        words = [0] * 104
        for off, value in ((0x08, oid), (0x18, comps & 0xFFFFFFFF), (0x1C, comps >> 32), (0x20, 4 if comps else 0),
                           (0x24, 4 if comps else 0), (0x9C, owner), (0xA0, 9000), (0xA4, 12000), (0xD0, card)):
            words[(off - 8) // 4] = value
        return {"address": hex(addr), "vtable_offset": hex(0x1CAC170), "candidate": True, "words": words}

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

    def test_only_evolution_slots_count(self):
        from rootless.rich_view import RichView
        deck = [{"card_id": 26000001 + i, "evolution_card_id": 13000001 + i, "evolution_cycles_required": 2,
                 "slot_words": [0, form]} for i, form in enumerate((1, 2, 1, 0, 0, 0, 0, 0))]
        out = RichView._evolutions([2, 5, 0, 7, 0, 0, 0, 0], deck)      # a hero and a plain card never block the rest
        self.assertEqual([(e["evolvable"], e["progress"], e["ready"]) for e in out[:4]],
                         [(True, 2, True), (False, 0, None), (True, 0, False), (False, 0, None)])
        self.assertIsNone(RichView._evolutions([3] + [0] * 7, deck))
        self.assertIsNone(RichView._evolutions(None, deck))

    def test_only_our_commands_are_read(self):
        m, base = self.mem, 0x70000000
        manager, world, ours, theirs, queue, items, card = (base + i * 0x1000000 for i in range(7))
        m.put(world, 0x40, x30=("Q", theirs), x38=("Q", ours))
        m.put(ours, 8, x0=("Q", 111))
        m.put(theirs, 8, x0=("Q", 222))
        m.put(manager, 0x40, x38=("Q", queue))
        m.put(queue, 0x18, x8=("Q", items), x14=("i", 2))
        m.put(card, 0x48, x44=("i", 26000014))
        m.put(items, 16, x0=("Q", base + 0x8000000), x8=("Q", base + 0x9000000))
        for addr, key in ((base + 0x8000000, 111), (base + 0x9000000, 222)):
            m.put(addr, 0x54, x0=("Q", m.libg_base), x10=("i", 495), x14=("Q", key), x2c=("i", 9000),
                  x30=("i", 20000), x38=("Q", card), x48=("I", 2 << 22), x50=("i", 3))
        out = self.view._own_commands(manager, world, 1, 500, [{}, {"card_id": 26000014}])
        self.assertEqual([(c["owner"], c["cardId"], c["deckSlot"], c["playNumber"]) for c in out],
                         [(1, 26000014, 1, 3)])

    def test_enemy_private_state_stays_unknown(self):
        _, rich = self.build()
        self.assertIsNone(rich["players"][0]["abilityRuntime"])
        self.assertIsNone(rich["players"][0]["evolutionRuntime"])

    def test_other_game_version_keeps_the_basic_view(self):
        from rootless.rich_view import supported
        self.assertTrue(supported(172612006, "x86_64"))
        self.assertFalse(supported(160635013, "x86_64"))
        self.assertFalse(supported(172612006, "arm64-v8a"))


if __name__ == "__main__":
    unittest.main()
