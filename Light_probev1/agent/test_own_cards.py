"""Cards of the account, read from the game's memory: a card is called missing only when that is sure."""
import json
import re
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import light_app as A
from rootless import collection as C

LIBG, HEAP, PAGES = 0x7000_0000_0000, 0x7100_0000_0000, 6
ENTRY, DECK_ENTRY, DATA, HOLDER = LIBG + 0x100, LIBG + 0x140, LIBG + 0x200, LIBG + 0x300
CARDS = [26_000_000 + i for i in range(20)] + [28_000_000 + i for i in range(10)]


class Game:
    """A small memory of the game, read the way pc_memory.GuestProcessMemory does."""
    libg_base, libg_end = LIBG, LIBG + 0x1000

    def __init__(self):
        self.ram, self.top = bytearray(PAGES * C.PAGE), 0x100

    def put(self, fmt, *values, at=None):
        if at is None:
            at, self.top = self.top, self.top + (struct.calcsize(fmt) + 15 & ~15)
        struct.pack_into(fmt, self.ram, at, *values)
        return HEAP + at

    def entry(self, card, vtable=ENTRY):
        return self.put("<3Q", vtable, 0, self.put("<Q60xI", DATA, card))

    def holds(self, entries, room=None, at=None):
        array = self.put(f"<{len(entries)}Q", *entries)
        return self.put("<3Q2I", HOLDER, 0, array, room or len(entries), len(entries), at=at)

    def iter_heap_runs(self):
        return [(HEAP, list(range(PAGES)))]

    def read_page_run(self, pages):
        return b"".join(self.ram[p * C.PAGE:(p + 1) * C.PAGE] for p in pages)

    def read_va(self, va, size):
        at = va - HEAP
        return bytes(self.ram[at:at + size]) if 0 <= at <= len(self.ram) - size else None

    def is_game_ptr(self, ptr):
        return LIBG <= ptr < self.libg_end


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.game = Game()

    def test_the_collection(self):
        self.game.holds([self.game.entry(c) for c in reversed(CARDS)], room=64)
        self.assertEqual(C.read(self.game), CARDS)

    def test_a_deck_alone_is_not_a_collection(self):
        self.game.holds([self.game.entry(c) for c in CARDS[:8]])
        self.assertIsNone(C.read(self.game))

    def test_lists_that_are_something_else(self):
        g = self.game
        g.holds([g.entry(c) for c in CARDS[:-1] + CARDS[:1]])                          # a card twice
        g.holds([g.entry(c) for c in CARDS[:-1] + [54_000_001]])                       # an arena
        g.holds([g.entry(c) for c in CARDS[:-1]] + [g.entry(CARDS[-1], DECK_ENTRY)])   # two kinds of entries
        g.holds([g.entry(c) for c in CARDS[:-1]] + [0])                                # an empty place
        g.holds([g.entry(c) for c in CARDS[:-1]] + [HEAP + PAGES * C.PAGE])            # cannot be read
        self.assertIsNone(C.read(g))

    def test_a_list_across_two_blocks(self):
        with patch.object(C, "BLOCK", 4):
            self.game.holds([self.game.entry(c) for c in CARDS], at=4 * C.PAGE - 16)
            self.assertLess(self.game.top, 4 * C.PAGE - 16)
            self.assertEqual(C.read(self.game), CARDS)

    def test_memory_that_cannot_be_read(self):
        self.game.read_page_run = lambda pages: None
        self.assertIsNone(C.read(self.game))


class ApiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for p in (patch.object(A.L, "RUNS_DIR", self.dir), patch.object(A.time, "monotonic", lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)
        self.now, self.answer, self.asked = 1000.0, {"cards": CARDS}, []
        self.api = self.start()

    def start(self):
        api = A.Api.__new__(A.Api)
        api._cfg = {"world": "cr", "rootless": True, "adb": "127.0.0.1:16384"}
        api._venv_tool = lambda args, timeout: self.asked.append(args) or self.answer
        return api

    def cards(self, api=None):
        """What a page gets once the reading it started is over."""
        api = api or self.api
        api.own_cards()
        for t in threading.enumerate():
            if t.name.endswith("(_read_own_cards)"):
                t.join(10)
        r = api.own_cards()
        self.assertFalse(r["busy"])
        return r["cards"]

    def test_read_once_a_minute_at_most(self):
        self.assertEqual((self.cards(), self.cards()), (CARDS, CARDS))
        self.assertEqual(len(self.asked), 1)
        self.now += 61
        self.answer = {"cards": CARDS + [26_000_099]}                                  # a new card
        self.assertEqual(self.cards(), CARDS + [26_000_099])

    def test_the_game_is_closed(self):
        self.cards()
        for self.answer in ({"cards": None, "error": "start MuMu"}, {"ok": False, "error": "x"}, None, {"cards": ["x"]}):
            self.now += 61
            self.assertEqual(self.cards(), CARDS)
            self.assertEqual(self.cards(self.start()), CARDS)                          # Light AI started again
        (self.dir / "my_cards.json").unlink()
        self.assertIsNone(self.cards(self.start()))                                    # never read: not known

    def test_a_damaged_file(self):
        (self.dir / "my_cards.json").write_text("{", encoding="utf-8")
        self.answer = None
        self.assertIsNone(self.cards())

    def test_never_while_the_ai_plays(self):
        self.api._starting = True
        self.assertIsNone(self.cards())
        self.assertEqual(self.asked, [])

    def test_another_world_or_without_rootless(self):
        self.cards()
        for key, value in (("world", "nr"), ("rootless", False)):
            api = self.start()
            api._cfg[key] = value
            self.assertEqual(api.own_cards(), {"cards": None, "busy": False})
        self.assertEqual(len(self.asked), 1)


class CopyTest(unittest.TestCase):
    """The game refuses a deck with a card the account does not have: it is sent without that card."""
    IDS = CARDS[:7] + [26_000_072]

    def setUp(self):
        ApiTest.setUp(self)
        self.sent, self.told = [], []
        run = lambda cmd, **_: self.sent.append(cmd[-1]) or SimpleNamespace(returncode=0, stdout="", stderr="")
        for p in (patch.object(A.L, "adb_connected", return_value=True), patch.object(A.subprocess, "run", run)):
            p.start()
            self.addCleanup(p.stop)

    def start(self):
        api = ApiTest.start(self)
        api._log = lambda text, kind="": self.told.append(text)
        api._window = None
        return api

    def copy(self, ids, api=None):
        r = (api or self.api).copy_deck("copyDeck?deck=" + ";".join(map(str, ids)) + "&tt=159000000")
        return r, [int(i) for i in re.search(r"deck=([\d;]+)&tt=159000000&l=Royals", self.sent.pop())[1].split(";")] if self.sent else None

    def test_without_the_card_it_does_not_have(self):
        r, sent = self.copy(self.IDS)
        self.assertEqual((r["ok"], r["without"], sent), (True, ["Archer Queen"], self.IDS[:7]))
        self.assertEqual(len(r["cards"]), 8)
        self.assertTrue(self.told[-1].startswith("Deck sent to MuMu without Archer Queen: "))
        self.assertEqual(self.copy(self.IDS), (r, None))                               # pressed twice: sent once
        self.answer = {"cards": CARDS + [26_000_072]}                                  # won since: the kept deck is whole
        again = self.start()
        self.assertEqual([c["id"] for c in again.copied_decks()[0]["cards"]], self.IDS)
        self.assertEqual(self.copy(self.IDS, again)[1], self.IDS)

    def test_a_deck_it_has(self):
        r, sent = self.copy(CARDS[:8])
        self.assertEqual((r["without"], sent), ([], CARDS[:8]))

    def test_not_known_what_it_has(self):
        self.answer = None
        self.assertEqual(self.copy(self.IDS)[1], self.IDS)
        (self.dir / "my_cards.json").write_text(json.dumps(CARDS), encoding="utf-8")   # from another day: not sure
        r, sent = self.copy(self.IDS, self.start())
        self.assertEqual((r["without"], sent), ([], self.IDS))

    def test_none_of_its_cards(self):
        r, sent = self.copy([26_000_060 + i for i in range(8)])
        self.assertEqual((r["ok"], sent), (False, None))


if __name__ == "__main__":
    unittest.main()
