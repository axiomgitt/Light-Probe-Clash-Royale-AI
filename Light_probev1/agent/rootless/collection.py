"""The cards the account in MuMu has, read from the game's memory (read-only; the game must be past its loading screen).

Nothing leaves this PC, and no address of a game version is needed: the game keeps the collection as a list
(address, room, count) of card entries, each of which points to the data of its card. Only a list where every entry is a
different card counts. No sure answer = None: a card is never said to be missing on a guess.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any, Iterator

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PAGE, BLOCK = 4096, 4096                         # bytes in a page, pages read at a time
FEWEST, MOST = 16, 400                           # a deck (8) is not a collection
CARDS = range(26_000_000, 29_000_000)            # troops, buildings, spells
ENTRY_CARD, CARD_ID, LIST_OWNER = 0x10, 0x44, 0x10


def _lists(proc: Any) -> Iterator[tuple[int, int]]:
    """(address, count) of what looks like a list held by an object of the game."""
    low, high = proc.libg_base, proc.libg_end
    for _va, pages in proc.iter_heap_runs():
        for i in range(0, len(pages), BLOCK):
            raw = proc.read_page_run(pages[i:i + BLOCK + 1])          # one page more: a list may sit across two blocks
            if raw is None:
                continue
            q = np.frombuffer(raw, dtype=np.uint64)
            if len(q) < 4:
                continue
            owner, address, size = q[:-3], q[2:-1], q[3:]
            room, count = size & np.uint64(0xFFFFFFFF), size >> np.uint64(32)
            for k in np.nonzero((owner >= low) & (owner < high) & (count >= FEWEST) & (count <= room) & (room <= MOST)
                                & (address > 0xFFFF) & (address & np.uint64(7) == 0))[0]:
                yield int(address[k]), int(count[k])


def _cards(proc: Any, address: int, count: int) -> frozenset[int] | None:
    """The cards of a list, or None when it is not a list of different cards."""
    raw = proc.read_va(address, count * 8)
    if raw is None:
        return None
    kind, found = None, set()
    for ptr in struct.unpack(f"<{count}Q", raw):
        entry = proc.read_va(ptr, ENTRY_CARD + 8) if ptr and not ptr & 7 else None
        if entry is None:
            return None
        vtable, card = struct.unpack_from("<Q", entry)[0], struct.unpack_from("<Q", entry, ENTRY_CARD)[0]
        data = proc.read_va(card, CARD_ID + 4) if card and not card & 7 else None
        if data is None or not proc.is_game_ptr(vtable) or not proc.is_game_ptr(struct.unpack_from("<Q", data)[0]):
            return None
        gid = struct.unpack_from("<I", data, CARD_ID)[0]
        if gid not in CARDS or gid in found or kind not in (None, vtable):
            return None
        kind = vtable
        found.add(gid)
    return frozenset(found)


def read(proc: Any) -> list[int] | None:
    lists = {c for c in (_cards(proc, a, n) for a, n in set(_lists(proc))) if c}
    return sorted(frozenset().union(*lists)) or None


def main() -> dict:
    from rootless.mumu_memory import MuMuPhysicalMemory
    from rootless.pc_memory import PCMemoryReader
    from rootless.rootless_probe import friendly_error, resolve_instance

    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", default=None)
    try:
        phys = MuMuPhysicalMemory(index=resolve_instance(parser.parse_args().serial))
        try:
            return {"cards": read(PCMemoryReader(phys=phys).proc)}
        finally:
            phys.close()
    except Exception as err:
        return {"cards": None, "error": friendly_error(err)}


if __name__ == "__main__":
    print("RESULT = " + json.dumps(main()), flush=True)
