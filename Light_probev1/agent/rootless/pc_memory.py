"""Read-only Windows host RAM reader for Official Clash Royale (Google Play Games on PC).

Reads com.supercell.clashroyale memory directly from the Windows host VM process
(crosvm.exe) via standard read-only Win32 OpenProcess(PROCESS_VM_READ |
PROCESS_QUERY_INFORMATION) + ReadProcessMemory — with zero ADB, zero Android
root, zero ptrace/injection, and zero memory writes.

How it works:
1. Locates the active crosvm.exe process and maps its Guest Physical RAM (GPA)
   from MEM_MAPPED VirtualQueryEx allocations, verified by the Android kernel
   command line ('androidboot.') at GPA 0x20000.
2. Dynamically recovers all active x86_64 process PML4 (CR3) page tables with
   zero hardcoded kernel offsets (100% KASLR-proof) by finding the shared
   kernel-half PML4 signature across guest physical pages.
3. Identifies com.supercell.clashroyale by its mapped x86_64 libg.so ELF64
   image (DT_SONAME / PT_LOAD extent / vtable layout) and stack cmdline, then
   translates Guest Virtual Addresses (GVA -> GPA -> HVA) through its 4-level
   x86_64 page tables with a fast per-snapshot TLB cache.
4. Provides RawSignatureScanner (IDA-style byte + wildcard pattern scanning over
   libg.so, process heap, or raw physical RAM) and PCMemoryReader — a drop-in
   compatible replacement for memory_state.Reader emitting the exact same JSON
   snapshot schema as memory_probe.c at ~1-3 ms per battle tick.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
import struct
import threading
import time
from . import fine_clock
from typing import Iterable, Sequence

if os.name == 'nt':
    from ctypes import wintypes

import numpy as np

from .game_build import BUILDS, build_offsets, layout
from .tower_types import KING_TOWERS

# Win32 constants (strictly read-only access — never request write or debug)
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
READ_ONLY_ACCESS = PROCESS_VM_READ | PROCESS_QUERY_INFORMATION
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_MAPPED = 0x40000
PAGE_READWRITE = 0x04

# x86_64 4-level paging constants
PAGE_SIZE = 4096
PAGE_MASK = ~0xFFF
ADDR_MASK = 0x000FFFFFFFFFF000
PTE_PRESENT = 0x1
PTE_RW = 0x2
PTE_USER = 0x4
PTE_PS = 0x80
PTE_NX = 1 << 63

# High RAM starts above the 32-bit PCI MMIO hole on x86_64 crosvm
HIGH_RAM_GPA_BASE = 0x100000000
CMDLINE_GPA = 0x20000
MIN_GUEST_RAM_SPAN = 256 * 1024 * 1024

# Bounded search caps matching memory_probe.c
SEARCH_BYTES = 2048 * 1024 * 1024
SEARCH_SECONDS = 12.0
# A slow PC (busy, few cores, guest RAM paged out) reads the game's heap at ~40 MB/s instead of ~400 MB/s, so a
# 500-600 MB heap needs 15-25 s. Inside preflight() and discover() a pass that is still moving keeps going past
# SEARCH_SECONDS, up to SEARCH_SECONDS_MAX, but stops at once when its own pace says it cannot finish by then or when
# no new bytes were counted for SEARCH_STALL_SECONDS (bytes are counted per stripe, so this mostly catches a pass stuck
# checking one stripe's candidates). The caller's deadline and Stop always win. Only time changes: a pass must still
# finish complete, and every candidate goes through the same checks.
# The ceiling is what an in-battle attach can still use: a discovery reads the heap twice and then the battle state,
# within HOST_RAM_ATTEMPT_MAX_SECONDS (memory_play.host_ram_attempt_seconds). A PC slower than this fails the lobby
# check cleanly instead of starting a battle it cannot attach to.
HOST_RAM_ATTEMPT_MAX_SECONDS = 75.0
SEARCH_SECONDS_MAX = (HOST_RAM_ATTEMPT_MAX_SECONDS - 2.0) / 2.5   # 29.2 s: the slowest pass an attach is sized for
# The lobby check accepts only a pass with a margin under that (the guest can be busier in a battle, the heap a little
# bigger). In a battle, discover() lets a moving pass run to its attempt's deadline (the attach sizes that deadline).
LOBBY_SEARCH_SECONDS_MAX = 0.75 * SEARCH_SECONDS_MAX              # 21.9 s
SEARCH_STALL_SECONDS = 5.0
ABORT_CHECK_SECONDS = 0.2     # how often a running search asks the session whether Stop was pressed
PROGRESS_AFTER_SECONDS = 3.0  # a search that runs longer than this reports its progress about once a second
# Cap on candidates still live in the game's object manager; dead leftovers of earlier battles don't count.
SCAN_CANDIDATE_CAP = 256
# The battle's object manager (each battle object's +0x10, the state's +0x40) points at the state root and the world
# (build 172612006, checked in live battles). discover() follows these instead of a second heap pass; _link_world
# cross-checks every link and the heap search still runs whenever one doesn't hold.
MANAGER_STATE_OFF = 0x68
MANAGER_WORLD_OFF = 0xA8
# World scan caps: real worlds carry an 8-card deck (strict cap of 8); non-deck [p0, p1] pointer pairs in
# heap RAM (vectors/caches/structs pointing at both kings) use a separate safety cap so they cannot exhaust
# the 8-world cap before _world_candidates() filters down to the unique deck-bearing world.
WORLDSCAN_DECK_CAP = 8
WORLDSCAN_RAW_CAP = 128
STRIPE_MAX_PAGES = 1024       # 4 MiB max contiguous physical stripe read
STRIPE_MAX_GAP_PAGES = 64     # Coalesce nearby heap pages across <= 256 KiB physical gaps
TARGET_PACKAGE = 'com.supercell.clashroyale'

_ASCII_IDENT = frozenset(
    list(range(ord('A'), ord('Z') + 1))
    + list(range(ord('a'), ord('z') + 1))
    + list(range(ord('0'), ord('9') + 1))
    + [ord('_')]
)


def _u32(buf: bytes | memoryview, off: int) -> int:
    return struct.unpack_from('<I', buf, off)[0]


def _i32(buf: bytes | memoryview, off: int) -> int:
    return struct.unpack_from('<i', buf, off)[0]


def _u64(buf: bytes | memoryview, off: int) -> int:
    return struct.unpack_from('<Q', buf, off)[0]


def _u32_list(buf: bytes | memoryview, start: int = 0, length: int | None = None) -> list[int]:
    end = len(buf) if length is None else start + length
    count = (end - start) // 4
    if count <= 0:
        return []
    return list(struct.unpack_from(f'<{count}I', buf, start))


def _planned_bytes(runs) -> int:
    """Heap bytes a full pass over these runs reads (what 'Searched X of Y MB' counts), capped at SEARCH_BYTES."""
    return min(SEARCH_BYTES, sum(len(gpas) for _va, gpas in runs) * PAGE_SIZE)


def _valid_ascii_name(raw: bytes) -> str | None:
    if not raw:
        return None
    prev_space = True
    for b in raw:
        if b in _ASCII_IDENT:
            prev_space = False
        elif b == 0x20 and not prev_space:
            prev_space = True
        else:
            return None
    if prev_space:
        return None
    return raw.decode('ascii')


def _all_deployment_vtables() -> frozenset[int]:
    vtables = set()
    for profile in BUILDS.values():
        v = profile.get('deployment_vtable')
        if isinstance(v, str):
            vtables.add(int(v, 16))
        elif isinstance(v, int):
            vtables.add(v)
    return frozenset(vtables)


# ---------------------------------------------------------------------------
# Layer 1: Guest Physical RAM Backends (Windows crosvm.exe + test backend)
# ---------------------------------------------------------------------------

class PhysicalMemoryBackend:
    """Abstract read-only Guest Physical Address (GPA) memory backend."""

    host_pid: int = 0
    backend_name: str = 'generic'

    def regions(self) -> list[tuple[int, int, int]]:
        """Return sorted list of (gpa_start, gpa_end, host_base)."""
        raise NotImplementedError

    def max_gpa(self) -> int:
        regs = self.regions()
        return max((end for _, end, _ in regs), default=0)

    def refresh_regions(self) -> None:
        return None

    def read_gpa(self, gpa: int, size: int) -> bytes | None:
        raise NotImplementedError

    def read_gpa_into(self, gpa: int, dest_ptr: int, size: int) -> int:
        """Read up to size bytes into raw buffer pointer; return bytes read."""
        data = self.read_gpa(gpa, size)
        if not data:
            return 0
        ctypes.memmove(dest_ptr, data, len(data))
        return len(data)

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class BytesPhysicalMemory(PhysicalMemoryBackend):
    """In-memory GPA backend for unit tests and offline fixture replay."""

    def __init__(self, segments: Sequence[tuple[int, bytes | bytearray]], *, host_pid: int = 12345):
        self.host_pid = host_pid
        self.backend_name = 'memory-fixture'
        self._segs: list[tuple[int, int, bytearray]] = []
        for gpa, data in sorted(segments, key=lambda x: x[0]):
            buf = bytearray(data)
            self._segs.append((gpa, gpa + len(buf), buf))
        self._starts = [s[0] for s in self._segs]

    def regions(self) -> list[tuple[int, int, int]]:
        return [(s, e, s) for s, e, _ in self._segs]

    def read_gpa(self, gpa: int, size: int) -> bytes | None:
        if size <= 0 or gpa < 0:
            return b'' if size == 0 else None
        idx = bisect_right(self._starts, gpa) - 1
        if idx < 0:
            return None
        s, e, buf = self._segs[idx]
        if gpa + size > e:
            return None
        off = gpa - s
        return bytes(buf[off:off + size])


if os.name == 'nt':
    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]


    class _MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ('BaseAddress', ctypes.c_void_p),
            ('AllocationBase', ctypes.c_void_p),
            ('AllocationProtect', wintypes.DWORD),
            ('PartitionId', wintypes.WORD),
            ('_pad', wintypes.WORD),
            ('RegionSize', ctypes.c_size_t),
            ('State', wintypes.DWORD),
            ('Protect', wintypes.DWORD),
            ('Type', wintypes.DWORD),
        ]


def _win32_kernel32():
    if os.name != 'nt':
        raise RuntimeError('PC host RAM reading requires Windows.')
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.VirtualQueryEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.POINTER(_MEMORY_BASIC_INFORMATION),
        ctypes.c_size_t,
    ]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.ReadProcessMemory.restype = wintypes.BOOL
    return k32


def list_processes_by_name(names: Sequence[str] = ('crosvm.exe',)) -> list[tuple[int, str]]:
    """Return [(pid, exe_name), ...] matching any lowercase name in names."""
    k32 = _win32_kernel32()
    wanted = {n.lower() for n in names}
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        raise OSError(f'CreateToolhelp32Snapshot failed: {ctypes.get_last_error()}')
    out: list[tuple[int, str]] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            exe = entry.szExeFile
            if exe.lower() in wanted:
                out.append((int(entry.th32ProcessID), exe))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


class CrosvmPhysicalMemory(PhysicalMemoryBackend):
    """Read-only Windows host RAM reader attached to Google Play Games' crosvm.exe."""

    def __init__(self, pid: int | None = None):
        self._k32 = _win32_kernel32()
        self.backend_name = 'crosvm-host-ram'
        self._handle: int | None = None
        self.host_pid: int = 0
        self._low_ab: int = 0
        self._high_ab: int | None = None
        self._regions: list[tuple[int, int, int]] = []
        self._starts: list[int] = []
        self._map: tuple[list[tuple[int, int, int]], list[int]] = ([], [])
        self._ram_end_gpa: int | None = None
        self._last_refresh: float = 0.0
        self.cmdline: str = ''
        self._got = ctypes.c_size_t()
        self._got_ref = ctypes.byref(self._got)
        self._rpm = self._k32.ReadProcessMemory
        self._read_buffers = threading.local()
        self._attach(pid)

    def _query_allocations(self, handle: int) -> dict[int, list[tuple[int, int, int, int]]]:
        allocs: dict[int, list[tuple[int, int, int, int]]] = {}
        addr = 0
        mbi = _MEMORY_BASIC_INFORMATION()
        mbi_size = ctypes.sizeof(mbi)
        while self._k32.VirtualQueryEx(handle, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_size):
            base = mbi.BaseAddress or 0
            ab = mbi.AllocationBase or 0
            if mbi.State in (MEM_COMMIT, MEM_RESERVE) and mbi.Type == MEM_MAPPED and ab:
                allocs.setdefault(ab, []).append((base, int(mbi.RegionSize), int(mbi.State), int(mbi.Protect)))
            nxt = base + int(mbi.RegionSize)
            if nxt <= addr:
                break
            addr = nxt
        return allocs

    def _inspect_pid(self, pid: int) -> tuple[int, int, int | None, list[tuple[int, int, int]], str, int] | None:
        handle = self._k32.OpenProcess(READ_ONLY_ACCESS, False, pid)
        if not handle:
            return None
        try:
            allocs = self._query_allocations(handle)
            large = []
            for ab, regs in sorted(allocs.items()):
                span = (regs[-1][0] + regs[-1][1]) - ab
                committed = sum(sz for _, sz, st, pr in regs if st == MEM_COMMIT and pr == PAGE_READWRITE)
                if span >= MIN_GUEST_RAM_SPAN and committed >= 64 * 1024 * 1024:
                    large.append((ab, span, committed, regs))
            if not large:
                self._k32.CloseHandle(handle)
                return None

            low_entry = None
            cmdline = ''
            buf = ctypes.create_string_buffer(0x1000)
            rd = ctypes.c_size_t(0)
            for item in large:
                ab = item[0]
                ok = self._k32.ReadProcessMemory(handle, ctypes.c_void_p(ab + CMDLINE_GPA), buf, 0x1000, ctypes.byref(rd))
                if ok and rd.value >= 64 and b'androidboot.' in buf.raw[:rd.value]:
                    low_entry = item
                    cmdline = buf.raw[:rd.value].split(b'\x00', 1)[0].decode('ascii', 'replace')
                    break
            if low_entry is None:
                self._k32.CloseHandle(handle)
                return None

            low_ab, low_span, _, low_regs = low_entry
            # High RAM (above 4 GiB PCI hole) immediately follows low_ab + low_span in crosvm.
            high_entry = next((it for it in large if it[0] == low_ab + low_span), None)
            if high_entry is None:
                # Fallback: pick the first other large block that is not a duplicate mapping of low RAM.
                for it in large:
                    if it[0] == low_ab:
                        continue
                    ok = self._k32.ReadProcessMemory(handle, ctypes.c_void_p(it[0] + CMDLINE_GPA), buf, 256, ctypes.byref(rd))
                    if not (ok and b'androidboot.' in buf.raw[:rd.value]):
                        high_entry = it
                        break

            regs_out = self._build_regions(low_ab, low_regs, high_entry[0] if high_entry else None, high_entry[3] if high_entry else [])
            return (handle, low_ab, high_entry[0] if high_entry else None, regs_out, cmdline, len(large))
        except Exception:
            self._k32.CloseHandle(handle)
            return None

    @staticmethod
    def _build_regions(
        low_ab: int,
        low_regs: list[tuple[int, int, int, int]],
        high_ab: int | None,
        high_regs: list[tuple[int, int, int, int]],
    ) -> list[tuple[int, int, int]]:
        out: list[tuple[int, int, int]] = []
        for base, sz, st, pr in low_regs:
            if st == MEM_COMMIT and pr == PAGE_READWRITE:
                gpa = base - low_ab
                out.append((gpa, gpa + sz, base))
        if high_ab is not None:
            for base, sz, st, pr in high_regs:
                if st == MEM_COMMIT and pr == PAGE_READWRITE:
                    gpa = HIGH_RAM_GPA_BASE + (base - high_ab)
                    out.append((gpa, gpa + sz, base))
        out.sort(key=lambda r: r[0])
        return out

    def _attach(self, pid: int | None) -> None:
        pids = [pid] if pid is not None else [p for p, _ in list_processes_by_name(('crosvm.exe',))]
        if not pids:
            raise RuntimeError('Google Play Games VM (crosvm.exe) is not running. Open Clash Royale on your PC first.')
        candidates = []
        for candidate_pid in pids:
            info = self._inspect_pid(candidate_pid)
            if info is not None:
                candidates.append((candidate_pid, info))
        if not candidates:
            raise RuntimeError(
                'Could not read guest RAM from crosvm.exe. Open Clash Royale via Google Play Games on PC '
                'and ensure Light AI runs under the same Windows user account.'
            )
        # Prefer single-mapping crosvm process (len(large) <= 2) with maximum committed guest RAM.
        candidates.sort(key=lambda item: (item[1][5] <= 2, sum(e - s for s, e, _ in item[1][3])), reverse=True)
        chosen_pid, chosen = candidates[0]
        for other_pid, other in candidates[1:]:
            self._k32.CloseHandle(other[0])
        self.host_pid = chosen_pid
        self._handle, self._low_ab, self._high_ab, regions, self.cmdline, _ = chosen
        starts = [r[0] for r in regions]
        self._regions = regions
        self._starts = starts
        self._map = (regions, starts)

    def regions(self) -> list[tuple[int, int, int]]:
        return list(self._map[0] if hasattr(self, '_map') else self._regions)

    def refresh_regions(self) -> None:
        if not self._handle:
            return
        allocs = self._query_allocations(self._handle)
        low_regs = allocs.get(self._low_ab, [])
        high_regs = allocs.get(self._high_ab, []) if self._high_ab is not None else []
        regions = self._build_regions(self._low_ab, low_regs, self._high_ab, high_regs)
        starts = [r[0] for r in regions]
        self._regions = regions
        self._starts = starts
        self._map = (regions, starts)

    def _gpa_to_hva(self, gpa: int, size: int) -> int | None:
        regions, starts = self._map if hasattr(self, '_map') else (self._regions, self._starts)
        n_reg = len(regions)
        if n_reg == 0:
            return None
        s0, e0, h0 = regions[0]
        if s0 <= gpa:
            if gpa + size <= e0:
                return h0 + (gpa - s0)
            if n_reg >= 2:
                s1, e1, h1 = regions[1]
                if s1 <= gpa and gpa + size <= e1:
                    return h1 + (gpa - s1)
            if n_reg <= 2:
                return None
        else:
            return None
        idx = bisect_right(starts, gpa) - 1
        if idx < 0:
            return None
        s, e, hva = regions[idx]
        if gpa + size <= e:
            return hva + (gpa - s)
        return None

    def _ram_end(self) -> int:
        """Highest guest address inside crosvm's RAM mappings (committed or not yet committed)."""
        if self._ram_end_gpa is None:
            allocs = self._query_allocations(self._handle)
            end = 0
            for base_ab, off in ((self._low_ab, 0), (self._high_ab, HIGH_RAM_GPA_BASE)):
                regs = allocs.get(base_ab) if base_ab is not None else None
                if regs:
                    end = max(end, off + (regs[-1][0] + regs[-1][1]) - base_ab)
            self._ram_end_gpa = end
        return self._ram_end_gpa

    def _refresh_on_miss(self, gpa: int) -> bool:
        # crosvm commits guest RAM lazily, so a page the guest touched after attach can be missing from
        # the map. Refresh (throttled) when a miss falls inside guest RAM; addresses above it belong to
        # crosvm's GPU window, which has no host backing at all.
        now = time.monotonic()
        if now - self._last_refresh < 0.25 or gpa >= self._ram_end():
            return False
        self._last_refresh = time.monotonic()
        self.refresh_regions()
        return True

    def read_gpa(self, gpa: int, size: int) -> bytes | None:
        if size <= 0 or gpa < 0:
            return b'' if size == 0 else None
        if not self._handle:
            return None
        for attempt in (0, 1):
            hva = self._gpa_to_hva(gpa, size)
            if hva is not None:
                scratch = getattr(self, '_read_buffers', None)
                if scratch is None:
                    scratch = self._read_buffers = threading.local()
                if size <= 65536:
                    if not hasattr(scratch, 'buffer'):
                        scratch.buffer = ctypes.create_string_buffer(65536)
                        scratch.got = ctypes.c_size_t()
                        scratch.got_ref = ctypes.byref(scratch.got)
                    buf, rd, rd_ref = scratch.buffer, scratch.got, scratch.got_ref
                else:
                    buf = ctypes.create_string_buffer(size)
                    rd = ctypes.c_size_t(0)
                    rd_ref = ctypes.byref(rd)
                rd.value = 0
                if self._k32.ReadProcessMemory(self._handle, ctypes.c_void_p(hva), buf, size, rd_ref) and rd.value == size:
                    return ctypes.string_at(buf, size)
            if attempt == 1 or not self._refresh_on_miss(gpa):
                return None
        return None

    def read_gpa_into(self, gpa: int, dest_ptr: int, size: int) -> int:
        handle = self._handle
        if size <= 0 or gpa < 0 or not handle:
            return 0
        hva = self._gpa_to_hva(gpa, size)
        if hva is None:
            return 0
        if not self._rpm(handle, hva, dest_ptr, size, self._got_ref):
            return 0
        return int(self._got.value)

    def read_gpas_into(self, gpas: Sequence[int], dest_ptr: int) -> bool:
        handle = self._handle
        if not handle:
            return False
        n = len(gpas)
        if n == 0:
            return True
        regions, starts = self._map if hasattr(self, '_map') else (self._regions, self._starts)
        n_reg = len(regions)
        if n_reg == 0:
            return False
        rpm = self._rpm
        got = self._got
        got_ref = self._got_ref
        r0_s, r0_e, r0_h = regions[0]
        has_r1 = n_reg >= 2
        r1_s, r1_e, r1_h = regions[1] if has_r1 else (0, 0, 0)
        i = 0
        while i < n:
            start_gpa = gpas[i]
            j = i + 1
            prev = start_gpa
            while j < n:
                nxt = gpas[j]
                if nxt != prev + 4096:
                    break
                prev = nxt
                j += 1
            span = (j - i) << 12
            end_gpa = start_gpa + span
            if r0_s <= start_gpa and end_gpa <= r0_e:
                hva = r0_h + (start_gpa - r0_s)
            elif has_r1 and r1_s <= start_gpa and end_gpa <= r1_e:
                hva = r1_h + (start_gpa - r1_s)
            elif n_reg > 2:
                idx = bisect_right(starts, start_gpa) - 1
                if idx < 0:
                    return False
                rs, re_, rh = regions[idx]
                if end_gpa > re_:
                    return False
                hva = rh + (start_gpa - rs)
            else:
                return False
            if not rpm(handle, hva, dest_ptr + (i << 12), span, got_ref) or got.value != span:
                return False
            i = j
        return True

    def close(self) -> None:
        if self._handle:
            self._k32.CloseHandle(self._handle)
            self._handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Layer 2: KASLR-Proof x86_64 Page-Table Walker & Process/libg.so Discovery
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class KernelPML4Signature:
    slot511: int
    check_slot: int
    check_val: int
    pml4_count: int


@dataclass(frozen=True)
class LibgInfo:
    base: int
    end: int
    soname: str
    build_id: str | None
    exec_ranges: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class ProcessTarget:
    cr3: int
    kernel_sig: KernelPML4Signature
    libg: LibgInfo
    cmdline: str | None
    mapped_pages: int


def _read_u64_page(phys: PhysicalMemoryBackend, gpa: int) -> np.ndarray | None:
    raw = phys.read_gpa(gpa, PAGE_SIZE)
    if raw is None:
        return None
    return np.frombuffer(raw, dtype=np.uint64)


_DEFAULT_READ_U64_PAGE = _read_u64_page


class _PML4Candidates:
    """Bounded address/value metadata, rather than copies of guest RAM pages."""

    LIMIT = 262_144

    def __init__(self):
        self.pages: list[np.ndarray] = []
        self.count = 0
        self.overflow = False

    def add(self, base: int, idxs: np.ndarray, values: np.ndarray) -> None:
        if self.overflow:
            return
        self.count += len(idxs)
        if self.count > self.LIMIT:
            self.pages.clear()
            self.overflow = True
        elif len(idxs):
            self.pages.append(np.column_stack((
                np.uint64(base) + idxs.astype(np.uint64) * np.uint64(PAGE_SIZE), values[idxs],
            )))


def discover_kernel_pml4_signature(
    phys: PhysicalMemoryBackend, *, _candidates: _PML4Candidates | None = None,
) -> KernelPML4Signature:
    """Auto-detect the active guest Linux kernel's shared PML4[511] signature (KASLR-proof)."""
    max_gpa = phys.max_gpa()
    if max_gpa <= 0:
        raise RuntimeError('Guest physical RAM map is empty.')
    # Valid x86_64 Linux kernel PML4E[511]: Present=1, RW=1, PS=0, NX=0, reserved/ignored/cache bits 0.
    flag_mask = np.uint64(0xFFF0000000000F9B)
    # Secondary shared kernel PML4Es (slots 256..510) may have PTE_NX (bit 63) set (e.g. direct map).
    sec_flag_mask = np.uint64(0x7FF0000000000F9B)
    flag_want = np.uint64(0x0000000000000003)
    addr_mask = np.uint64(ADDR_MASK)
    max_u64 = np.uint64(max_gpa)

    counts: Counter[int] = Counter()
    # Tally valid kernel PML4E (slot, value) pairs across all candidate pages so a single non-PML4
    # page at a lower GPA that collides on slot 511 can never poison check_slot / check_val.
    slot_counts: dict[int, Counter[tuple[int, int]]] = {}
    chunk = 32 * 1024 * 1024
    buf = np.empty(chunk // 8, dtype=np.uint64)

    for gstart, gend, _ in phys.regions():
        sz = gend - gstart
        for off in range(0, sz, chunk):
            n = min(chunk, sz - off)
            got = phys.read_gpa_into(gstart + off, buf.ctypes.data, n)
            n_pages = got // PAGE_SIZE
            if n_pages <= 0:
                continue
            pages = buf[:n_pages * 512].reshape(n_pages, 512)
            s511 = pages[:, 511]
            paddrs = s511 & addr_mask
            valid = ((s511 & flag_mask) == flag_want) & (paddrs > 0) & (paddrs < max_u64)
            idxs = np.nonzero(valid)[0]
            if _candidates is not None:
                # Enumeration accepts matching pages outside discovery's kernel-count filter.
                _candidates.add(gstart + off, idxs, s511)
            for pi in idxs:
                page = pages[pi]
                knz = int(np.count_nonzero(page[256:]))
                if 2 <= knz <= 220:
                    val = int(s511[pi])
                    counts[val] += 1
                    k = page[256:511]
                    kp = k & addr_mask
                    kv = ((k & sec_flag_mask) == flag_want) & (kp > 0) & (kp < max_u64)
                    sec_idxs = np.nonzero(kv)[0]
                    if sec_idxs.size:
                        sc = slot_counts.setdefault(val, Counter())
                        for si in sec_idxs:
                            sc[(int(si) + 256, int(k[si]))] += 1

    for s511_val, cnt in counts.most_common(12):
        # Verify the target PDPT page exists and has at least one valid present entry.
        pdpt = _read_u64_page(phys, s511_val & ADDR_MASK)
        if pdpt is None:
            continue
        nz_pdpt = np.nonzero(pdpt & np.uint64(PTE_PRESENT))[0]
        if nz_pdpt.size == 0:
            continue
        sc = slot_counts.get(s511_val)
        if not sc:
            continue
        min_consensus = 1 if cnt == 1 else max(2, cnt // 4)
        for (check_slot, check_val), match_cnt in sc.most_common(16):
            if match_cnt < min_consensus:
                break
            check_pdpt = _read_u64_page(phys, check_val & ADDR_MASK)
            if check_pdpt is None:
                continue
            return KernelPML4Signature(
                slot511=s511_val,
                check_slot=check_slot,
                check_val=check_val,
                pml4_count=match_cnt,
            )
    raise RuntimeError('Could not locate guest x86_64 Linux PML4 page tables in VM RAM.')


def discover_process_cr3s(
    phys: PhysicalMemoryBackend,
) -> tuple[KernelPML4Signature, list[tuple[int, list[int]]]]:
    """One bulk pass plus targeted candidate reads; fall back if metadata exceeds its cap."""
    candidates = _PML4Candidates()
    sig = discover_kernel_pml4_signature(phys, _candidates=candidates)
    if candidates.overflow:
        return enumerate_process_cr3s(phys, sig)
    cr3s = []
    for batch in candidates.pages:
        for gpa in batch[batch[:, 1] == sig.slot511, 0]:
            page = _read_u64_page(phys, int(gpa))
            # Guest RAM can change during discovery: validate both entries again.
            if page is None or int(page[511]) != sig.slot511 or int(page[sig.check_slot]) != sig.check_val:
                continue
            slots = [int(i) for i in np.nonzero(page[:256] & np.uint64(PTE_PRESENT))[0]]
            if slots:
                cr3s.append((int(gpa), slots))
    return sig, cr3s


def enumerate_process_cr3s(
    phys: PhysicalMemoryBackend,
    sig: KernelPML4Signature | None = None,
) -> tuple[KernelPML4Signature, list[tuple[int, list[int]]]]:
    """Return (kernel_sig, [(cr3_gpa, user_pml4_slots), ...]) for all active guest user processes."""
    take = getattr(phys, 'take_process_cr3s', None)
    cached = take() if callable(take) else None
    if sig is None:
        if cached is not None:
            return cached
        return discover_process_cr3s(phys)
    s511 = np.uint64(sig.slot511)
    cs = sig.check_slot
    cv = np.uint64(sig.check_val)

    cr3s: list[tuple[int, list[int]]] = []
    chunk = 32 * 1024 * 1024
    buf = np.empty(chunk // 8, dtype=np.uint64)
    for gstart, gend, _ in phys.regions():
        sz = gend - gstart
        for off in range(0, sz, chunk):
            n = min(chunk, sz - off)
            got = phys.read_gpa_into(gstart + off, buf.ctypes.data, n)
            n_pages = got // PAGE_SIZE
            if n_pages <= 0:
                continue
            pages = buf[:n_pages * 512].reshape(n_pages, 512)
            hits = np.nonzero((pages[:, 511] == s511) & (pages[:, cs] == cv))[0]
            for pi in hits:
                p = pages[pi]
                user_slots = [int(i) for i in np.nonzero(p[:256] & np.uint64(PTE_PRESENT))[0]]
                if user_slots:
                    cr3s.append((gstart + off + int(pi) * PAGE_SIZE, user_slots))
    return sig, cr3s


class GuestProcessMemory:
    """Read-only virtual address space of one guest x86_64 process via its hardware CR3."""

    def __init__(
        self,
        phys: PhysicalMemoryBackend,
        cr3: int,
        kernel_sig: KernelPML4Signature | None = None,
        libg_base: int = 0,
        libg_end: int = 0,
    ):
        self.phys = phys
        self.cr3 = cr3
        self.unmapped_heap_pages = 0
        self.kernel_sig = kernel_sig
        self.libg_base = libg_base
        self.libg_end = libg_end
        self._tlb: dict[int, int] = {}
        self._pt_cache: dict[int, bytes] = {}

    def clear_cache(self) -> None:
        self._tlb.clear()
        self._pt_cache.clear()

    def _get_table(self, table_gpa: int) -> bytes | None:
        tbl = self._pt_cache.get(table_gpa)
        if tbl is None:
            raw = self.phys.read_gpa(table_gpa, PAGE_SIZE)
            if raw is not None and len(raw) == PAGE_SIZE:
                self._pt_cache[table_gpa] = raw
                return raw
            return None
        return tbl

    def verify_alive(self) -> bool:
        """Verify CR3 still holds the active kernel PML4 and (if set) libg ELF magic."""
        if _read_u64_page is _DEFAULT_READ_U64_PAGE and self.phys is not None:
            pml4 = self.phys.read_gpa(self.cr3, PAGE_SIZE)
            if pml4 is None or len(pml4) != PAGE_SIZE:
                return False
            if self.kernel_sig is not None:
                if _u64(pml4, 511 * 8) != self.kernel_sig.slot511 or _u64(pml4, self.kernel_sig.check_slot * 8) != self.kernel_sig.check_val:
                    return False
            # Seed the just-verified PML4 into the per-command cache so the immediate liveness walk
            # (and subsequent reads in this snapshot) do not re-read the exact same 4 KiB page.
            self._pt_cache[self.cr3] = pml4
        else:
            pml4_u64 = _read_u64_page(self.phys, self.cr3)
            if pml4_u64 is None:
                return False
            if self.kernel_sig is not None:
                if int(pml4_u64[511]) != self.kernel_sig.slot511 or int(pml4_u64[self.kernel_sig.check_slot]) != self.kernel_sig.check_val:
                    return False
            self._pt_cache.pop(self.cr3, None)
        if self.libg_base:
            # Bypass TLB for liveness verification.
            self._tlb.pop(self.libg_base & PAGE_MASK, None)
            hdr = self.read_va(self.libg_base, 4)
            if hdr != b'\x7fELF':
                # The header page can be out of guest memory while the game runs (see _find_libg_without_header):
                # then a page of the library that is known to be resident stands in for it.
                probe = getattr(self, 'alive_probe', None)
                if probe is None:
                    return False
                self._tlb.pop(probe & PAGE_MASK, None)
                if self.read_va(probe, 8) is None:
                    return False
        return True

    def va_to_gpa(self, va: int) -> int | None:
        if va < 0 or va >= (1 << 47):
            return None
        va_page = va & PAGE_MASK
        gpa_page = self._tlb.get(va_page)
        if gpa_page is not None:
            return gpa_page + (va & 0xFFF)

        pml4 = self._get_table(self.cr3)
        if pml4 is None:
            return None
        e4 = _u64(pml4, ((va >> 39) & 0x1FF) << 3)
        if not (e4 & PTE_PRESENT):
            return None

        pdpt = self._get_table(e4 & ADDR_MASK)
        if pdpt is None:
            return None
        e3 = _u64(pdpt, ((va >> 30) & 0x1FF) << 3)
        if not (e3 & PTE_PRESENT):
            return None
        if e3 & PTE_PS:
            # 1 GiB huge page
            base = e3 & 0x000FFFFFC0000000
            gpa = base + (va & 0x3FFFFFFF)
            self._tlb[va_page] = gpa & PAGE_MASK
            return gpa

        pd = self._get_table(e3 & ADDR_MASK)
        if pd is None:
            return None
        e2 = _u64(pd, ((va >> 21) & 0x1FF) << 3)
        if not (e2 & PTE_PRESENT):
            return None
        if e2 & PTE_PS:
            # 2 MiB large page
            base = e2 & 0x000FFFFFFFE00000
            gpa = base + (va & 0x1FFFFF)
            self._tlb[va_page] = gpa & PAGE_MASK
            return gpa

        pt = self._get_table(e2 & ADDR_MASK)
        if pt is None:
            return None
        e1 = _u64(pt, ((va >> 12) & 0x1FF) << 3)
        if not (e1 & PTE_PRESENT):
            return None
        gpa_page = e1 & ADDR_MASK
        self._tlb[va_page] = gpa_page
        return gpa_page + (va & 0xFFF)

    def read_va(self, va: int, size: int) -> bytes | None:
        if size <= 0:
            return b'' if size == 0 else None
        if va < 0 or va + size >= (1 << 47):
            return None
        first_page = va & PAGE_MASK
        last_page = (va + size - 1) & PAGE_MASK
        if first_page == last_page:
            gpa = self.va_to_gpa(va)
            if gpa is None:
                return None
            return self.phys.read_gpa(gpa, size)
        out = bytearray()
        cur = va
        rem = size
        while rem > 0:
            take = min(rem, PAGE_SIZE - (cur & 0xFFF))
            gpa = self.va_to_gpa(cur)
            if gpa is None:
                return None
            chunk = self.phys.read_gpa(gpa, take)
            if chunk is None or len(chunk) != take:
                return None
            out.extend(chunk)
            cur += take
            rem -= take
        return bytes(out)

    def read_u32(self, va: int) -> int | None:
        raw = self.read_va(va, 4)
        return _u32(raw, 0) if raw is not None else None

    def read_u64(self, va: int) -> int | None:
        raw = self.read_va(va, 8)
        return _u64(raw, 0) if raw is not None else None

    def is_game_ptr(self, ptr: int) -> bool:
        return self.libg_base <= ptr < self.libg_end

    def walk_user_pages(
        self,
        *,
        slots: Iterable[int] | None = None,
        require_rw: bool = False,
        require_nx: bool | None = None,
        skip_range: tuple[int, int] | None = None,
    ) -> list[tuple[int, int, int]]:
        """Return sorted [(va_page, gpa_page, pte), ...] matching page flags."""
        pml4 = _read_u64_page(self.phys, self.cr3)
        if pml4 is None:
            return []
        slot_list = list(slots) if slots is not None else [int(i) for i in np.nonzero(pml4[:256] & np.uint64(PTE_PRESENT))[0]]
        pages: list[tuple[int, int, int]] = []
        skip_a, skip_b = skip_range if skip_range is not None else (0, 0)

        for i4 in slot_list:
            e4 = int(pml4[i4])
            if not (e4 & PTE_PRESENT):
                continue
            pdpt = _read_u64_page(self.phys, e4 & ADDR_MASK)
            if pdpt is None:
                continue
            for i3 in np.nonzero(pdpt & np.uint64(PTE_PRESENT))[0]:
                e3 = int(pdpt[i3])
                if e3 & PTE_PS:
                    continue
                pd = _read_u64_page(self.phys, e3 & ADDR_MASK)
                if pd is None:
                    continue
                for i2 in np.nonzero(pd & np.uint64(PTE_PRESENT))[0]:
                    e2 = int(pd[i2])
                    if e2 & PTE_PS:
                        if require_rw and not (e2 & PTE_RW):
                            continue
                        if require_nx is True and not (e2 & PTE_NX):
                            continue
                        if require_nx is False and (e2 & PTE_NX):
                            continue
                        va_base = (i4 << 39) | (int(i3) << 30) | (int(i2) << 21)
                        gpa_base = e2 & 0x000FFFFFFFE00000
                        for k in range(512):
                            va_p = va_base + k * PAGE_SIZE
                            if skip_a <= va_p < skip_b:
                                continue
                            pages.append((va_p, gpa_base + k * PAGE_SIZE, e2))
                        continue
                    pt = _read_u64_page(self.phys, e2 & ADDR_MASK)
                    if pt is None:
                        continue
                    mask = np.uint64(PTE_PRESENT | PTE_USER | (PTE_RW if require_rw else 0) | (PTE_NX if require_nx is not None else 0))
                    want = np.uint64(PTE_PRESENT | PTE_USER | (PTE_RW if require_rw else 0) | (PTE_NX if require_nx is True else 0))
                    idxs = np.nonzero((pt & mask) == want)[0]
                    if idxs.size == 0:
                        continue
                    va_prefix = (i4 << 39) | (int(i3) << 30) | (int(i2) << 21)
                    for i1 in idxs:
                        va_p = va_prefix | (int(i1) << 12)
                        if skip_a <= va_p < skip_b:
                            continue
                        pte = int(pt[i1])
                        pages.append((va_p, pte & ADDR_MASK, pte))
        return pages

    def iter_heap_runs(self) -> list[tuple[int, list[int]]]:
        """Group writable non-executable user heap pages into contiguous VA runs."""
        self._last_heap_arrays = None
        self.unreadable_pt_pages = 0
        pml4 = _read_u64_page(self.phys, self.cr3)
        if pml4 is None:
            self.unreadable_pt_pages = 1
            return []
        # All the user half, without [libg_base, libg_end). Slot 255 holds the stack, but also the libraries and the
        # heap on some starts of Android: it draws their place at random when MuMu starts.
        slots = [int(i) for i in np.nonzero(pml4[:256] & np.uint64(PTE_PRESENT))[0]]
        if not slots:
            return []
        skip_a, skip_b = (self.libg_base, self.libg_end) if self.libg_base else (0, 0)
        read_into = getattr(self.phys, 'read_gpa_into', None)
        pt_buf = np.empty(512, dtype=np.uint64)
        pt_ptr = pt_buf.ctypes.data
        mask_u64 = np.uint64(PTE_PRESENT | PTE_USER | PTE_RW | PTE_NX)
        addr_mask_u64 = np.uint64(ADDR_MASK)
        huge_offsets = np.arange(512, dtype=np.uint64) << np.uint64(12)
        va_chunks: list[np.ndarray] = []
        gpa_chunks: list[np.ndarray] = []

        for i4 in slots:
            e4 = int(pml4[i4])
            if not (e4 & PTE_PRESENT):
                continue
            pdpt = _read_u64_page(self.phys, e4 & ADDR_MASK)
            if pdpt is None:
                self.unreadable_pt_pages += 1
                continue
            for i3 in np.nonzero(pdpt & np.uint64(PTE_PRESENT))[0]:
                e3 = int(pdpt[i3])
                if e3 & PTE_PS:
                    continue
                pd = _read_u64_page(self.phys, e3 & ADDR_MASK)
                if pd is None:
                    self.unreadable_pt_pages += 1
                    continue
                for i2 in np.nonzero(pd & np.uint64(PTE_PRESENT))[0]:
                    e2 = int(pd[i2])
                    va_prefix = (i4 << 39) | (int(i3) << 30) | (int(i2) << 21)
                    if e2 & PTE_PS:
                        if not (e2 & PTE_RW) or not (e2 & PTE_NX):
                            continue
                        gpa_base = e2 & 0x000FFFFFFFE00000
                        vas_2m = np.uint64(va_prefix) + huge_offsets
                        gpas_2m = np.uint64(gpa_base) + huge_offsets
                        if skip_b > skip_a and va_prefix < skip_b and va_prefix + (512 * PAGE_SIZE) > skip_a:
                            keep = (vas_2m < np.uint64(skip_a)) | (vas_2m >= np.uint64(skip_b))
                            vas_2m = vas_2m[keep]
                            gpas_2m = gpas_2m[keep]
                        if vas_2m.size:
                            va_chunks.append(vas_2m)
                            gpa_chunks.append(gpas_2m)
                        continue
                    pt_gpa = e2 & ADDR_MASK
                    if read_into is not None and read_into(pt_gpa, pt_ptr, PAGE_SIZE) == PAGE_SIZE:
                        pt = pt_buf
                    else:
                        pt = _read_u64_page(self.phys, pt_gpa)
                        if pt is None:
                            self.unreadable_pt_pages += 1
                            continue
                    idxs = np.flatnonzero((pt & mask_u64) == mask_u64)
                    if idxs.size == 0:
                        continue
                    vas_pt = np.uint64(va_prefix) | (idxs.astype(np.uint64) << np.uint64(12))
                    gpas_pt = pt[idxs] & addr_mask_u64
                    if skip_b > skip_a and va_prefix < skip_b and va_prefix + (512 * PAGE_SIZE) > skip_a:
                        keep = (vas_pt < np.uint64(skip_a)) | (vas_pt >= np.uint64(skip_b))
                        vas_pt = vas_pt[keep]
                        gpas_pt = gpas_pt[keep]
                    if vas_pt.size:
                        va_chunks.append(vas_pt)
                        gpa_chunks.append(gpas_pt)

        if not va_chunks:
            self.unmapped_heap_pages = 0
            return []
        all_vas = np.concatenate(va_chunks)
        all_gpas = np.concatenate(gpa_chunks)

        # Some guest pages (GPU-shared buffers above the guest RAM slots) have no readable host
        # backing at all. They are not game objects; dropping them lets the scan finish instead of
        # failing on the first one. A page the host maps but cannot read is still a read failure.
        regions = self.phys.regions()
        if regions:
            starts_arr = np.array([r[0] for r in regions], dtype=np.uint64)
            ends_arr = np.array([r[1] for r in regions], dtype=np.uint64)
            reg_idx = np.searchsorted(starts_arr, all_gpas, side='right') - 1
            valid = reg_idx >= 0
            if valid.any():
                valid_idx = np.where(valid, reg_idx, 0)
                valid &= (all_gpas + np.uint64(PAGE_SIZE)) <= ends_arr[valid_idx]
            before = int(all_vas.size)
            all_vas = all_vas[valid]
            all_gpas = all_gpas[valid]
            self.unmapped_heap_pages = before - int(all_vas.size)
            if all_vas.size == 0:
                return []
        else:
            self.unmapped_heap_pages = 0

        breaks = np.flatnonzero(np.diff(all_vas) != np.uint64(PAGE_SIZE)) + 1
        starts_i = np.concatenate(([0], breaks))
        ends_i = np.concatenate((breaks, [all_vas.size]))
        vas_list = all_vas.tolist()
        gpas_list = all_gpas.tolist()
        runs = [(vas_list[s], gpas_list[s:e]) for s, e in zip(starts_i.tolist(), ends_i.tolist())]
        # _plan_physical_stripes() needs these page arrays too: hand them over instead of rebuilding them from the lists.
        all_run_ends = np.repeat(all_vas[ends_i - 1] + np.uint64(PAGE_SIZE), ends_i - starts_i)
        self._last_heap_arrays = (runs, all_vas, all_gpas, all_run_ends)
        return runs

    def read_page_run(self, gpas: Sequence[int]) -> bytearray | None:
        """Read a sequence of 4 KiB physical pages, coalescing contiguous GPA ranges."""
        if not gpas:
            return bytearray()
        total_bytes = len(gpas) * PAGE_SIZE
        out = bytearray(total_bytes)
        mv = memoryview(out)
        # Prefer batch/direct zero-copy reads into `out` (avoids per-page ctypes buffer allocations
        # and copies across fragmented guest RAM); fall back to read_gpa on miss so lazy-commit
        # backends (e.g. CrosvmPhysicalMemory._refresh_on_miss) still refresh regions.
        read_gpas = getattr(self.phys, 'read_gpas_into', None)
        read_into = getattr(self.phys, 'read_gpa_into', None)
        base_ptr = ctypes.addressof((ctypes.c_char * total_bytes).from_buffer(out)) if (read_gpas is not None or read_into is not None) else 0
        if read_gpas is not None and read_gpas(gpas, base_ptr):
            return out
        i = 0
        n = len(gpas)
        while i < n:
            start_gpa = gpas[i]
            j = i + 1
            while j < n and gpas[j] == gpas[j - 1] + PAGE_SIZE:
                j += 1
            span = (j - i) * PAGE_SIZE
            off = i * PAGE_SIZE
            if read_into is not None and read_into(start_gpa, base_ptr + off, span) == span:
                i = j
                continue
            chunk = self.phys.read_gpa(start_gpa, span)
            if chunk is None or len(chunk) != span:
                return None
            mv[off:off + span] = chunk
            i = j
        return out


def _parse_elf64_info(proc: GuestProcessMemory, base_va: int) -> LibgInfo | None:
    """Parse an x86_64 ELF64 shared library header at base_va."""
    ehdr = proc.read_va(base_va, 64)
    if ehdr is None or len(ehdr) < 64:
        return None
    if ehdr[:6] != b'\x7fELF\x02\x01':  # ELF64 little-endian
        return None
    e_type, e_machine = struct.unpack_from('<HH', ehdr, 16)
    if e_type != 3 or e_machine != 0x3E:  # ET_DYN, EM_X86_64
        return None
    e_phoff = _u64(ehdr, 32)
    e_phentsize, e_phnum = struct.unpack_from('<HH', ehdr, 54)
    if e_phentsize != 56 or e_phnum == 0 or e_phnum > 64 or e_phoff > 0x4000:
        return None
    ph_raw = proc.read_va(base_va + e_phoff, e_phentsize * e_phnum)
    if ph_raw is None:
        return None

    max_end = 0
    exec_ranges: list[tuple[int, int]] = []
    dyn_vaddr = 0
    dyn_memsz = 0
    note_segs: list[tuple[int, int]] = []
    for idx in range(e_phnum):
        p_type, p_flags, _p_off, p_vaddr, _p_paddr, _p_filesz, p_memsz, _p_align = struct.unpack_from('<IIQQQQQQ', ph_raw, idx * 56)
        if p_type == 1:  # PT_LOAD
            seg_end = (p_vaddr + p_memsz + PAGE_SIZE - 1) & PAGE_MASK
            if seg_end > max_end:
                max_end = seg_end
            if p_flags & 1:  # PF_X
                exec_ranges.append((base_va + (p_vaddr & PAGE_MASK), base_va + seg_end))
        elif p_type == 2:  # PT_DYNAMIC
            dyn_vaddr, dyn_memsz = p_vaddr, p_memsz
        elif p_type == 4:  # PT_NOTE
            note_segs.append((p_vaddr, p_memsz))

    if max_end == 0:
        return None

    soname = ''
    if dyn_vaddr and 0 < dyn_memsz <= 0x10000:
        dyn = proc.read_va(base_va + dyn_vaddr, dyn_memsz)
        if dyn:
            strtab_va = None
            soname_off = None
            for off in range(0, len(dyn) - 15, 16):
                d_tag, d_val = struct.unpack_from('<qQ', dyn, off)
                if d_tag == 0:
                    break
                if d_tag == 5:  # DT_STRTAB
                    strtab_va = d_val if d_val >= base_va else base_va + d_val
                elif d_tag == 14:  # DT_SONAME
                    soname_off = d_val
            if strtab_va is not None and soname_off is not None and soname_off < 0x100000:
                sraw = proc.read_va(strtab_va + soname_off, 64)
                if sraw:
                    soname = sraw.split(b'\x00', 1)[0].decode('ascii', 'ignore')

    build_id = None
    for nv, nsz in note_segs:
        if not (0 < nsz <= 0x2000):
            continue
        nbuf = proc.read_va(base_va + nv, nsz)
        if not nbuf:
            continue
        pos = 0
        while pos + 12 <= len(nbuf):
            namesz, descsz, ntype = struct.unpack_from('<III', nbuf, pos)
            pos += 12
            name_aligned = (namesz + 3) & ~3
            desc_aligned = (descsz + 3) & ~3
            if pos + name_aligned + desc_aligned > len(nbuf):
                break
            nname = nbuf[pos:pos + namesz].rstrip(b'\x00')
            desc = nbuf[pos + name_aligned:pos + name_aligned + descsz]
            if nname == b'GNU' and ntype == 3 and 8 <= descsz <= 64:
                build_id = desc.hex()
                break
            pos += name_aligned + desc_aligned
        if build_id:
            break

    return LibgInfo(
        base=base_va,
        end=base_va + max_end,
        soname=soname,
        build_id=build_id,
        exec_ranges=tuple(exec_ranges),
    )


def _read_stack_cmdline(proc: GuestProcessMemory) -> str | None:
    """Extract process package/cmdline hint from guest virtual stack (slot 255)."""
    pages255 = proc.walk_user_pages(slots=(255,))
    for _va, gpa, _pte in reversed(pages255[-16:]):
        raw = proc.phys.read_gpa(gpa, PAGE_SIZE)
        if not raw:
            continue
        if TARGET_PACKAGE.encode('ascii') in raw:
            return TARGET_PACKAGE
        if b'ANDROID_' in raw or b'com.' in raw:
            for part in raw.split(b'\x00'):
                if part.startswith(b'com.') and 6 <= len(part) <= 80 and all(32 <= b < 127 for b in part):
                    return part.decode('ascii')
    return None


def _find_libg_without_header(proc: GuestProcessMemory, runs: list[tuple[int, int]]) -> LibgInfo | None:
    """Find libg.so when its ELF header page is not in guest memory (an idle game's file pages can be dropped).

    The big executable run lies somewhere inside the library, so the base is one of the page-aligned addresses
    just below that run's start. Each candidate base is verified against the build's exact relocated vtable
    entries (ptr - base == known relative offset) across all three anchor vtables so adjacent .data.rel.ro
    vtables at shifted page offsets can never false-match."""
    for version, profile in sorted(BUILDS.items(), reverse=True):
        size = profile.get('libg_size')
        expected_map = profile.get('vtable_entries')
        if not size or not expected_map:
            continue
        anchors = tuple(
            (int(profile[key], 16), expected_map.get(key))
            for key in ('targeting_vtable', 'champion_vtable', 'deployment_vtable')
        )
        if not all(entries and len(entries) >= 3 for _, entries in anchors):
            continue
        for start_va, page_count in runs:
            run_bytes = page_count * PAGE_SIZE
            if run_bytes < 8 * 1024 * 1024 or run_bytes > size:
                continue
            for back in range(0, (size - run_bytes) // PAGE_SIZE + 1):
                base = start_va - back * PAGE_SIZE
                if base <= 0:
                    break
                info = LibgInfo(base=base, end=base + size, soname='libg.so', build_id=None,
                                exec_ranges=((start_va, start_va + run_bytes),))
                if all(_looks_like_vtable(proc, info, off, entries) for off, entries in anchors):
                    return info
    return None


def _find_libg_in_process(proc: GuestProcessMemory, *, min_exec_pages: int = 1) -> LibgInfo | None:
    """Locate libg.so inside a guest process's virtual address space via ELF headers."""
    pml4 = _read_u64_page(proc.phys, proc.cr3)
    if pml4 is None:
        return None
    slots = [int(i) for i in np.nonzero(pml4[:256] & np.uint64(PTE_PRESENT))[0]]      # 255 too: see iter_heap_runs
    exec_pages = proc.walk_user_pages(slots=slots, require_rw=False, require_nx=False)
    if not exec_pages:
        return None

    # Group contiguous executable VA runs; check largest runs first (libg.so .text is ~20-40 MB).
    runs: list[tuple[int, int]] = []
    r_start = exec_pages[0][0]
    r_prev = r_start
    for va, _, _ in exec_pages[1:]:
        if va == r_prev + PAGE_SIZE:
            r_prev = va
        else:
            runs.append((r_start, (r_prev - r_start) // PAGE_SIZE + 1))
            r_start = va
            r_prev = va
    runs.append((r_start, (r_prev - r_start) // PAGE_SIZE + 1))
    runs.sort(key=lambda r: r[1], reverse=True)

    parsed_bases: dict[int, LibgInfo | None] = {}
    for start_va, page_count in runs:
        if page_count < min_exec_pages:
            continue
        # ELF header is either at start_va itself or in the preceding RO/RX pages
        # (search up to 32 MiB back so fragmented .text runs past +16 MiB still reach page 0).
        candidates = [start_va]
        for back in range(1, 8192):
            probe_va = start_va - back * PAGE_SIZE
            if probe_va < 0:
                break
            hdr = proc.read_va(probe_va, 6)
            if hdr == b'\x7fELF\x02\x01':
                candidates.insert(0, probe_va)
                break
        for base_va in candidates:
            if base_va not in parsed_bases:
                parsed_bases[base_va] = _parse_elf64_info(proc, base_va)
            info = parsed_bases[base_va]
            if info is None or not (info.base <= start_va < info.end):
                continue
            if info.soname == 'libg.so':
                return info
            # Fallback if DT_SONAME was stripped or paged out: large binary matching known vtables.
            if (info.end - info.base) >= 16 * 1024 * 1024 and _match_build_by_vtables(proc, info) is not None:
                return info
    return _find_libg_without_header(proc, runs)


def _looks_like_vtable(
    proc: GuestProcessMemory,
    info: LibgInfo,
    vtable_offset: int,
    expected_entries: Sequence[int] | None = None,
) -> bool:
    """Check whether libg_base + vtable_offset matches the expected vtable entries."""
    va = info.base + vtable_offset
    if va + 24 > info.end:
        return False
    raw = proc.read_va(va, 24)
    if raw is None or len(raw) < 24:
        return False
    ptrs = struct.unpack('<3Q', raw)
    if expected_entries is not None:
        if len(expected_entries) < 3:
            return False
        return tuple(p - info.base for p in ptrs) == tuple(expected_entries[:3])
    hits = sum(1 for p in ptrs if info.base <= p < info.end)
    return hits >= 2


def _match_build_by_vtables(proc: GuestProcessMemory, info: LibgInfo) -> int | None:
    """Identify Clash Royale client build version by checking exact known vtable layouts."""
    matched: list[int] = []
    for version, profile in sorted(BUILDS.items(), reverse=True):
        expected_map = profile.get('vtable_entries')
        if not expected_map:
            continue
        ok = True
        for key in ('targeting_vtable', 'champion_vtable', 'deployment_vtable'):
            off = int(profile[key], 16)
            entries = expected_map.get(key)
            if not entries or not _looks_like_vtable(proc, info, off, entries):
                ok = False
                break
        if ok:
            matched.append(version)
    return matched[0] if matched else None


def find_clash_royale_process(
    phys: PhysicalMemoryBackend,
    *,
    min_exec_pages: int = 1,
    fallback_budget_s: float = 10.0,
) -> ProcessTarget:
    """Locate com.supercell.clashroyale's CR3 and libg.so base inside Guest Physical RAM."""
    sig, cr3s = enumerate_process_cr3s(phys)
    if not cr3s:
        raise RuntimeError('No active Android user processes found in VM RAM.')

    # Score candidate processes: prefer exact TARGET_PACKAGE match, skip known non-CR processes.
    ranked: list[tuple[int, int, str | None]] = []
    for cr3, slots in cr3s:
        proc = GuestProcessMemory(phys, cr3, sig)
        cmdline = _read_stack_cmdline(proc) if 255 in slots else None
        if cmdline and cmdline != TARGET_PACKAGE:
            continue
        score = 10_000_000 if cmdline == TARGET_PACKAGE else len(slots) * 100
        ranked.append((score, cr3, cmdline))
    ranked.sort(reverse=True)

    fallback_deadline: float | None = None
    for _score, cr3, cmdline in ranked:
        if cmdline != TARGET_PACKAGE:
            now = time.monotonic()
            if fallback_deadline is None:
                fallback_deadline = now + fallback_budget_s
            elif now >= fallback_deadline:
                break
        proc = GuestProcessMemory(phys, cr3, sig)
        libg = _find_libg_in_process(proc, min_exec_pages=min_exec_pages)
        if libg is not None:
            return ProcessTarget(
                cr3=cr3,
                kernel_sig=sig,
                libg=libg,
                cmdline=cmdline or TARGET_PACKAGE,
                mapped_pages=0,
            )

    if getattr(phys, 'backend_name', '') == 'mumu-host-ram':
        raise RuntimeError(
            'Clash Royale (com.supercell.clashroyale / libg.so) could not be found in MuMu host RAM. '
            'Open Clash Royale in MuMu and wait for the lobby to load, or set MuMu RAM to 4 GB / enable root + Observer helpers.'
        )
    raise RuntimeError(
        'Clash Royale (com.supercell.clashroyale / libg.so) is not running inside Google Play Games on PC. '
        'Open Clash Royale on your PC and wait for the game screen to load.'
    )


def list_guest_processes(phys: PhysicalMemoryBackend) -> list[dict]:
    """Diagnostic helper: list active guest processes discovered via CR3 page tables."""
    sig, cr3s = enumerate_process_cr3s(phys)
    out = []
    for cr3, slots in cr3s:
        proc = GuestProcessMemory(phys, cr3, sig)
        cmdline = _read_stack_cmdline(proc) if 255 in slots else None
        pages = len(proc.walk_user_pages())
        out.append(dict(cr3=hex(cr3), mapped_mb=round(pages * 4 / 1024, 1), slots=slots, cmdline=cmdline))
    out.sort(key=lambda x: x['mapped_mb'], reverse=True)
    return out


# ---------------------------------------------------------------------------
# Layer 3: Raw Byte-Pattern Signature Scanner (AoB with ?? wildcards)
# ---------------------------------------------------------------------------

def parse_signature(pattern: str) -> tuple[bytes, bytes]:
    """Parse IDA/Cheat-Engine pattern like '48 8B 05 ?? ?? ?? ??' into (bytes, mask)."""
    tokens = pattern.strip().split()
    if not tokens:
        raise ValueError('Empty byte signature pattern.')
    raw = bytearray()
    mask = bytearray()
    for tok in tokens:
        if tok in ('?', '??', '*'):
            raw.append(0)
            mask.append(0)
        else:
            val = int(tok, 16)
            if not 0 <= val <= 0xFF:
                raise ValueError(f'Invalid byte token in signature: {tok!r}')
            raw.append(val)
            mask.append(0xFF)
    if not any(mask):
        raise ValueError('Signature pattern must include at least one non-wildcard byte.')
    return bytes(raw), bytes(mask)


def _best_fixed_anchor(pat: bytes, mask: bytes) -> tuple[int, bytes]:
    """Find the longest contiguous non-wildcard slice for C-speed bytes.find()."""
    best_start, best_len = 0, 0
    cur_start, cur_len = 0, 0
    for i, m in enumerate(mask):
        if m == 0xFF:
            if cur_len == 0:
                cur_start = i
            cur_len += 1
            if cur_len > best_len:
                best_start, best_len = cur_start, cur_len
        else:
            cur_len = 0
    return best_start, pat[best_start:best_start + best_len]


def scan_buffer_pattern(
    buf: bytes,
    pat: bytes,
    mask: bytes,
    *,
    base_addr: int = 0,
    alignment: int = 1,
    max_hits: int = 64,
) -> list[int]:
    """Fast wildcard pattern scan over a raw byte buffer."""
    plen = len(pat)
    blen = len(buf)
    if plen == 0 or blen < plen:
        return []
    anchor_off, anchor = _best_fixed_anchor(pat, mask)
    check_pairs = [(i, pat[i]) for i in range(plen) if mask[i] == 0xFF and not (anchor_off <= i < anchor_off + len(anchor))]
    hits: list[int] = []
    pos = anchor_off
    limit = blen - plen
    while len(hits) < max_hits:
        idx = buf.find(anchor, pos)
        if idx == -1:
            break
        cand = idx - anchor_off
        if cand > limit:
            break
        if alignment == 1 or ((base_addr + cand) % alignment == 0):
            if all(buf[cand + i] == b for i, b in check_pairs):
                hits.append(base_addr + cand)
        pos = idx + 1
    return hits


class RawSignatureScanner:
    """Raw byte-pattern scanner over libg.so, process heap, or raw Guest Physical RAM."""

    def __init__(self, phys: PhysicalMemoryBackend, proc: GuestProcessMemory | None = None):
        self.phys = phys
        self.proc = proc

    def scan(
        self,
        pattern: str | tuple[bytes, bytes],
        *,
        scope: str = 'libg',
        max_hits: int = 64,
        alignment: int = 1,
    ) -> list[int]:
        pat, mask = parse_signature(pattern) if isinstance(pattern, str) else pattern
        hits: list[int] = []
        if scope == 'physical':
            chunk = 16 * 1024 * 1024
            overlap = max(0, len(pat) - 1)
            for gstart, gend, _ in self.phys.regions():
                for off in range(0, gend - gstart, chunk):
                    n = min(chunk + overlap, gend - gstart - off)
                    data = self.phys.read_gpa(gstart + off, n)
                    if not data:
                        continue
                    found = scan_buffer_pattern(
                        data, pat, mask,
                        base_addr=gstart + off,
                        alignment=alignment,
                        max_hits=max_hits - len(hits),
                    )
                    for addr in found:
                        if addr < gstart + off + chunk:
                            hits.append(addr)
                    if len(hits) >= max_hits:
                        return hits
            return hits

        if self.proc is None:
            raise ValueError(f'Process target is required for scope={scope!r}')

        if scope == 'libg':
            va = self.proc.libg_base
            end = self.proc.libg_end
            chunk = 4 * 1024 * 1024
            overlap = max(0, len(pat) - 1)
            while va < end and len(hits) < max_hits:
                step = min(chunk, end - va)
                read_len = min(step + overlap, end - va)
                data = self.proc.read_va(va, read_len)
                if data:
                    found = scan_buffer_pattern(
                        data, pat, mask,
                        base_addr=va,
                        alignment=alignment,
                        max_hits=max_hits - len(hits),
                    )
                    for addr in found:
                        if addr < va + step:
                            hits.append(addr)
                else:
                    # Fallback page-by-page across unmapped holes inside libg PT_LOAD gap.
                    for pva in range(va, va + step, PAGE_SIZE):
                        pdata = self.proc.read_va(pva, PAGE_SIZE)
                        if pdata:
                            hits.extend(scan_buffer_pattern(
                                pdata, pat, mask,
                                base_addr=pva,
                                alignment=alignment,
                                max_hits=max_hits - len(hits),
                            ))
                            if len(hits) >= max_hits:
                                break
                va += step
            return hits

        if scope == 'heap':
            for run_va, gpas in self.proc.iter_heap_runs():
                data = self.proc.read_page_run(gpas)
                if not data:
                    continue
                hits.extend(scan_buffer_pattern(
                    data, pat, mask,
                    base_addr=run_va,
                    alignment=alignment,
                    max_hits=max_hits - len(hits),
                ))
                if len(hits) >= max_hits:
                    return hits
            return hits

        raise ValueError(f'Unsupported signature scan scope: {scope!r}')


# ---------------------------------------------------------------------------
# Layer 4: PCMemoryReader (Drop-In Compatible with memory_state.Reader)
# ---------------------------------------------------------------------------

def _is_duel_count(count: int, cap: int) -> bool:
    return count in (16, 24, 32) and count <= cap <= 64


class PCMemoryReader:
    """Direct Windows host-PC RAM observer matching memory_state.Reader's exact contract.

    Zero ADB, zero Android root, zero emulator IPC, strictly read-only.
    """

    def __init__(
        self,
        own: int = 1,
        early_deployments: bool = False,
        combat_fields: bool = False,
        *,
        device=None,
        phys: PhysicalMemoryBackend | None = None,
        min_exec_pages: int = 1,
        owns_phys: bool | None = None,
    ):
        if own not in (0, 1):
            raise ValueError('Bad owner')
        self.own = own
        self.early_deployments = early_deployments
        self.combat_fields = combat_fields
        self.fast = None
        self.discovery_report: dict = {}
        self._min_exec_pages = min_exec_pages
        self._owns_phys = phys is None or owns_phys is True
        self._closed = False
        self.phys: PhysicalMemoryBackend = phys if phys is not None else CrosvmPhysicalMemory()
        if device is None:
            try:
                from .pc_window import PCDevice
                self.device = PCDevice()
            except Exception:
                self.device = None
        else:
            self.device = device
        try:
            self.target: ProcessTarget = find_clash_royale_process(self.phys, min_exec_pages=min_exec_pages)
            self.proc = GuestProcessMemory(
                self.phys,
                self.target.cr3,
                self.target.kernel_sig,
                libg_base=self.target.libg.base,
                libg_end=self.target.libg.end,
            )
            detected = _match_build_by_vtables(self.proc, self.target.libg)
            if detected is not None:
                self.proc.alive_probe = self.target.libg.base + int(layout(detected)['champion_vtable'], 16)
            self.scanner = RawSignatureScanner(self.phys, self.proc)
            self.pid = str(self.phys.host_pid)
            # Generation token changes whenever crosvm restarts, CR3 reallocates, or libg ASLR changes.
            self.process_start: int = ((self.phys.host_pid & 0xFFFFF) << 44) ^ (self.target.cr3 >> 12) ^ (self.target.libg.base >> 12)
            self.game_version: int = detected or 0
            self.abi: str = 'x86_64'
            self._deployment_vtables = _all_deployment_vtables()
        except BaseException:
            try:
                self.close()
            except Exception:
                pass
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_phys and self.phys is not None:
            self.phys.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def verify_build(self, allow_unvalidated: bool = False) -> dict:
        if not self.proc.verify_alive():
            raise ValueError('Clash Royale process exited or changed before build verification')
        detected = _match_build_by_vtables(self.proc, self.target.libg)
        if detected is None:
            raise ValueError(
                'Official PC Clash Royale libg.so vtable layout does not match any calibrated build '
                f'(libg_base={hex(self.target.libg.base)}, build_id={self.target.libg.build_id or "unknown"}). '
                'Observation offsets must be revalidated.'
            )
        profile = layout(detected)
        if not profile['autoplay_validated'] and not allow_unvalidated:
            raise ValueError(f'Game {detected} observer verification is in progress. Autoplay remains paused.')
        self.game_version = detected
        # Deterministic fingerprint of ELF header + build_id for manifest logging.
        ehdr = self.proc.read_va(self.target.libg.base, 4096) or b''
        fp = hashlib.sha256(ehdr).hexdigest()
        return dict(
            version=detected,
            abi=self.abi,
            libg_sha256=profile['libg_sha256'],
            libg_header_sha256=fp,
            libg_base=hex(self.target.libg.base),
            libg_size=self.target.libg.end - self.target.libg.base,
            build_id=self.target.libg.build_id,
            host_pid=self.phys.host_pid,
            cr3=hex(self.target.cr3),
            source='windows-pc-host-ram',
        )

    # -- Exact port of memory_probe.c read-only decoders ----------------------

    # -- Search time: fixed 12 s, or adaptive inside preflight()/discover() -----

    adaptive_search = False      # set only for the duration of preflight() and discover()
    search_ceiling = SEARCH_SECONDS_MAX   # the adaptive limit of a pass; preflight() and discover() set their own
    abort_check = None           # callable -> True when the session's Stop was pressed (memory_play sets it)
    search_progress_cb = None    # callable(scanned_bytes, planned_bytes) for a long search (memory_play sets it)
    last_search_pace = None      # (scanned_bytes, seconds, planned_bytes) of the last entity scan pass

    def _pass_cap(self) -> float:
        return self.search_ceiling if self.adaptive_search else SEARCH_SECONDS

    def _begin_pass(self, start_t: float, planned: int) -> None:
        planned = max(0, min(int(planned), SEARCH_BYTES))
        # planned bytes, bytes at the last progress, time of the last progress, last progress report, last Stop check
        # and the clock reading of the last time check (the pass's running time, without another clock read)
        self._pass_state = [planned, 0, start_t, start_t, start_t, start_t]

    def _pass_planned(self) -> int:
        state = getattr(self, '_pass_state', None)
        return state[0] if state else 0

    def _over_time(self, now: float, start_t: float, deadline: float | None, total: int) -> bool:
        """True when the running search pass must stop for time. `now` is the caller's clock reading (no extra
        clock reads here). Raises CommandAborted when Stop was pressed. Outside preflight()/discover() this is the
        old fixed rule (SEARCH_SECONDS or the deadline). Adaptive: past SEARCH_SECONDS the pass continues only while
        it read new bytes within SEARCH_STALL_SECONDS and its own pace finishes it by search_ceiling."""
        state = getattr(self, '_pass_state', None)
        if state is None:
            state = self._pass_state = [0, 0, start_t, start_t, start_t, start_t]
        planned = state[0]
        state[5] = now
        if deadline is not None and now >= deadline:
            return True
        if total > state[1]:
            state[1] = total
            state[2] = now
        check = self.abort_check
        if check is not None and now - state[4] >= ABORT_CHECK_SECONDS:
            state[4] = now
            if check():
                from .device import CommandAborted
                raise CommandAborted('The command was stopped.')
        elapsed = now - start_t
        report = self.search_progress_cb
        if report is not None and planned > 0 and elapsed >= PROGRESS_AFTER_SECONDS and now - state[3] >= 1.0:
            state[3] = now
            try:
                report(int(total), int(planned))
            except Exception:
                pass   # a progress line must never break a search
        if elapsed < SEARCH_SECONDS:
            return False
        ceiling = self.search_ceiling
        if not self.adaptive_search or elapsed >= ceiling:
            return True
        if total <= 0 or planned <= 0 or now - state[2] >= SEARCH_STALL_SECONDS:
            return True
        return elapsed * planned / total > ceiling

    def expected_pass_seconds(self) -> float | None:
        """How long one full heap pass takes on this PC, from the last entity scan's own pace (None before any)."""
        pace = self.last_search_pace
        if not pace:
            return None
        scanned, seconds, planned = pace
        if scanned <= 0 or seconds <= 0 or planned <= 0:
            return None
        return seconds * planned / scanned

    def _search_limited(self, total: int, found: int, cap: int, start_t: float, deadline: float | None) -> int:
        if total >= SEARCH_BYTES:
            return 1
        if found >= cap:
            return 2
        now = time.monotonic()
        if self._over_time(now, start_t, deadline, total):
            return 3
        return 0

    @staticmethod
    def _search_summary(mode: str, total: int, found: int, limited: int) -> dict:
        reasons = ('complete', 'byte_limit', 'candidate_limit', 'time_limit', 'read_failed')
        return dict(
            kind='search_summary',
            mode=mode,
            complete=(limited == 0),
            reason=reasons[limited],
            scanned_bytes=int(total),
            candidate_count=int(found),
            byte_limit=SEARCH_BYTES,
        )

    def _read_combat_components(self, addr: int, obj_bytes: bytes, *, prefetched=None) -> list[dict]:
        n = _u32(obj_bytes, 0x24)
        cap = _u32(obj_bytes, 0x20)
        if n == 0 or n > cap or cap > 64:
            return []
        prefetched = prefetched or {}
        ptrs_raw = prefetched.get((_u64(obj_bytes, 0x18), n * 8))
        if ptrs_raw is None:
            ptrs_raw = self.proc.read_va(_u64(obj_bytes, 0x18), n * 8)
        if ptrs_raw is None:
            return []
        ptrs = struct.unpack(f'<{n}Q', ptrs_raw)
        out: list[dict] = []
        sizes = {0: 0x90, 2: self._offsets()['hp_read_bytes'], 3: 0x60}
        for i in range(n):
            sz = sizes.get(i, 0)
            if not sz:
                continue
            ptr = ptrs[i]
            if ptr == 0:
                continue
            c = prefetched.get((ptr, sz))
            if c is None:
                c = self.proc.read_va(ptr, sz)
            if c is None or not self.proc.is_game_ptr(_u64(c, 0)) or _u64(c, 8) != addr:
                continue
            out.append(dict(
                slot=i,
                address=hex(ptr),
                vtable_offset=hex(_u64(c, 0) - self.proc.libg_base),
                words=_u32_list(c, 0, sz),
            ))
        return out

    def _offsets(self) -> dict:
        if not self.game_version:
            raise ValueError('Clash Royale build version is undetected; observation offsets cannot be selected.')
        return build_offsets(self.game_version)

    def _emit_entity(self, addr: int, rows: list[dict], vector_ctx=None, *,
                     entity_bytes: int | None = None,
                     data_cache: dict[int, tuple[list[int], str | None] | None] | None = None,
                     require_member: bool = False) -> bool:
        offs = self._offsets()
        if entity_bytes is None:
            entity_bytes = offs['entity_read_bytes']
        b = self.proc.read_va(addr, entity_bytes)
        if b is None or not self.proc.is_game_ptr(_u64(b, 0)):
            return False
        mgr_addr = _u64(b, 0x10)
        member = 0
        count = -1
        if vector_ctx is not None and mgr_addr == vector_ctx[0]:
            count = vector_ctx[1]
            member = vector_ctx[2].get(addr, 0)
        elif mgr_addr:
            mgr = self.proc.read_va(mgr_addr, 24)
            if mgr is not None:
                cap = _u32(mgr, 0x10)
                length = _u32(mgr, 0x14)
                if 0 < length <= cap <= 2048:
                    vec_raw = self.proc.read_va(_u64(mgr, 8), length * 8)
                    if vec_raw is not None:
                        count = length
                        vec = struct.unpack(f'<{length}Q', vec_raw)
                        member = sum(1 for p in vec if p == addr)

        if require_member and member < 1:
            # Not listed by the game's manager vector: a dead leftover. Skipped before the costly hp/name reads.
            return False

        row: dict = dict(
            address=hex(addr),
            vtable_offset=hex(_u64(b, 0) - self.proc.libg_base),
            candidate=True,
            words=_u32_list(b, 8, entity_bytes - 8),
            manager_vector_count=count,
            membership_matches=member,
            manager_address=hex(mgr_addr),
        )

        cc = _u32(b, 0x24)
        capc = _u32(b, 0x20)
        if 2 < cc <= capc <= 64:
            cp_ptr = _u64(b, 0x18)
            cp_raw = self.proc.read_va(cp_ptr, cc * 8) if cp_ptr else None
            if cp_raw is not None:
                cp = struct.unpack(f'<{cc}Q', cp_raw)
                hp_bytes = offs['hp_read_bytes']
                hp = self.proc.read_va(cp[2], hp_bytes) if cp[2] else None
                if hp is not None and _u64(hp, 8) == addr:
                    row['hp'] = _i32(hp, 16)
                    row['max_hp'] = _i32(hp, 20)
                    row['shield'] = _i32(hp, offs['hp_shield_off'])
                    row['max_shield'] = _i32(hp, offs['hp_max_shield_off'])
                    if self.combat_fields:
                        row['combat_components'] = self._read_combat_components(
                            addr, b, prefetched={(cp_ptr, cc * 8): cp_raw, (cp[2], hp_bytes): hp})

        data_addr = _u64(b, 0x48)
        if data_addr:
            if data_cache is not None and data_addr in data_cache:
                cached = data_cache[data_addr]
            else:
                data = self.proc.read_va(data_addr, 96)
                if data is not None and self.proc.is_game_ptr(_u64(data, 0)):
                    data_words = _u32_list(data, 8, 88)
                    length = _u32(data, 0x28)
                    label_raw = None
                    if 0 < length < 8:
                        label_raw = data[0x30:0x30 + length]
                    elif 0 < length < 65:
                        name_ptr = _u64(data, 0x30)
                        if name_ptr:
                            label_raw = self.proc.read_va(name_ptr, length)
                    name = _valid_ascii_name(label_raw) if label_raw is not None else None
                    cached = (data_words, name)
                else:
                    cached = None
                if data_cache is not None:
                    data_cache[data_addr] = cached
            if cached is not None:
                row['data_address'] = hex(data_addr)
                row['data_words'] = list(cached[0])
                if cached[1] is not None:
                    row['data_name_candidate'] = cached[1]

        rows.append(row)
        return True

    def _read_vector(self, seed: int, rows: list[dict], *, seed_head: bytes | None = None) -> bool:
        b = seed_head if (seed_head is not None and len(seed_head) >= 24) else self.proc.read_va(seed, 24)
        if b is None or not self.proc.is_game_ptr(_u64(b, 0)):
            return False
        mgr_addr = _u64(b, 16)
        m = self.proc.read_va(mgr_addr, 24)
        if m is None:
            return False
        n = _u32(m, 20)
        cap = _u32(m, 16)
        if not (0 < n <= cap <= 2048):
            return False
        vec_ptr = _u64(m, 8)
        vec_raw = self.proc.read_va(vec_ptr, n * 8)
        if vec_raw is None:
            return False
        vec = struct.unpack(f'<{n}Q', vec_raw)
        if sum(1 for p in vec if p == seed) != 1:
            return False
        counts: dict[int, int] = {}
        for p in vec:
            counts[p] = counts.get(p, 0) + 1
        entity_bytes = self._offsets()['entity_read_bytes']
        # Scoped strictly to this single vector pass (discarded on return): avoids re-reading
        # identical CharacterData/name structs for duplicate unit types within one snapshot.
        data_cache: dict[int, tuple[list[int], str | None] | None] = {}
        start_idx = len(rows)
        for ptr in vec:
            self._emit_entity(ptr, rows, vector_ctx=(mgr_addr, n, counts),
                              entity_bytes=entity_bytes, data_cache=data_cache)
        # Post-read consistency check: verify manager length, buffer pointer, and elements did not change.
        m_after = self.proc.read_va(mgr_addr, 24)
        after_n = _u32(m_after, 20) if m_after is not None else -1
        after_ptr = _u64(m_after, 8) if m_after is not None else -1
        if after_n != n or after_ptr != vec_ptr:
            for r in rows[start_idx:]:
                if r.get('candidate'):
                    r['manager_vector_count'] = after_n
        else:
            vec_after = self.proc.read_va(vec_ptr, n * 8)
            if vec_after != vec_raw:
                for r in rows[start_idx:]:
                    if r.get('candidate'):
                        r['membership_matches'] = 0
        return True

    def _read_champion(self, root: int, player: bytes, slot: int) -> dict | None:
        offs = self._offsets()
        ptr = _u64(player, offs['player_champion_off'] + slot * 8)
        if ptr == 0:
            return None
        b = self.proc.read_va(ptr, 0xB0)
        if b is None or not self.proc.is_game_ptr(_u64(b, 0)) or _u64(b, 0x20) != root:
            return None
        champ: dict = dict(
            address=hex(ptr),
            vtable_offset=hex(_u64(b, 0) - self.proc.libg_base),
            words=_u32_list(b, 0, 0xB0),
        )
        char_ptr = _u64(b, 0x90)
        ability_off = offs['char_ability_off']
        data = self.proc.read_va(char_ptr, ability_off + 8) if char_ptr else None
        if data is not None and self.proc.is_game_ptr(_u64(data, 0)):
            champ['character_data'] = hex(char_ptr)
            champ['character_id'] = _u32(data, offs['card_id_off'])
            length = _u32(data, 0x28)
            raw_name = None
            if 0 < length < 8:
                raw_name = data[0x30:0x30 + length]
            elif 0 < length < 65:
                name_ptr = _u64(data, 0x30)
                if name_ptr:
                    raw_name = self.proc.read_va(name_ptr, length)
            if raw_name is not None:
                name = _valid_ascii_name(raw_name)
                if name is not None:
                    champ['character_name'] = name
            ability_ptr = _u64(data, ability_off)
            ability = self.proc.read_va(ability_ptr, 0xC0) if ability_ptr else None
            if ability is not None and self.proc.is_game_ptr(_u64(ability, 0)):
                champ['ability_data_words'] = _u32_list(ability, 0, 0xC0)

        members_vec_ptr = _u64(b, 0xA0)
        v = self.proc.read_va(members_vec_ptr, 16) if members_vec_ptr else None
        if v is not None:
            cap = _u32(v, 8)
            count = _u32(v, 12)
            if count <= cap <= 8:
                if count == 0:
                    champ['members'] = []
                else:
                    m_ptr = _u64(v, 0)
                    mraw = self.proc.read_va(m_ptr, count * 8) if m_ptr else None
                    if mraw is not None:
                        champ['members'] = [hex(p) for p in struct.unpack(f'<{count}Q', mraw)]
        return champ

    def _read_player_keys(self, w: bytes) -> list[str] | None:
        """Both sides' raw 8-byte account keys (*(w + 0x30), *(w + 0x38)) as hex, exactly as memory_probe.c prints them."""
        k0 = self.proc.read_va(_u64(w, 0x30), 8)
        k1 = self.proc.read_va(_u64(w, 0x38), 8)
        if k0 is None or k1 is None or len(k0) != 8 or len(k1) != 8:
            return None
        return [bytes(k0).hex(), bytes(k1).hex()]

    def _read_world(self, addr: int, own: int, rows: list[dict], *,
                    prefetched=None, emit_player_keys: bool = False) -> bool:
        offs = self._offsets()
        prefetched = prefetched or {}
        w = prefetched.get((addr, 0x200))
        if w is None:
            w = self.proc.read_va(addr, 0x200)
        if w is None:
            return False
        p0_addr = _u64(w, 0xE0)
        p1_addr = _u64(w, 0xE8)
        head_bytes = offs['entity_head_bytes']
        player_bytes = offs['player_read_bytes']
        side_off = offs['entity_side_off']
        x_off = offs['entity_x_off']
        y_off = offs['entity_y_off']
        p0 = prefetched.get((p0_addr, player_bytes)) if own == 0 else None
        if p0 is None:
            p0 = prefetched.get((p0_addr, head_bytes))
        need_p = max(head_bytes, player_bytes)
        if p0 is None or len(p0) < need_p:
            p0 = self.proc.read_va(p0_addr, need_p)
            if p0 is None and need_p > head_bytes:
                p0 = self.proc.read_va(p0_addr, head_bytes)
        p1 = self.proc.read_va(p1_addr, need_p)
        if p1 is None and need_p > head_bytes:
            p1 = self.proc.read_va(p1_addr, head_bytes)
        if p0 is None or p1 is None:
            return False
        if not self.proc.is_game_ptr(_u64(p0, 0)) or not self.proc.is_game_ptr(_u64(p1, 0)):
            return False
        if _u32(p0, side_off) != 0 or _u32(p1, side_off) != 1 or _u64(p0, 16) != _u64(p1, 16):
            return False
        if _u32(p0, x_off) != 9000 or _u32(p1, x_off) != 9000 or _u32(p0, y_off) != 3000 or _u32(p1, y_off) != 29000:
            return False

        player_addr = p0_addr if own == 0 else p1_addr
        own_buf = p0 if own == 0 else p1
        opp_addr = p1_addr if own == 0 else p0_addr
        opp_buf = p1 if own == 0 else p0
        if len(own_buf) >= player_bytes:
            player = own_buf[:player_bytes]
        else:
            player = self.proc.read_va(player_addr, player_bytes)
        if player is None:
            return False
        opp_player = opp_buf[:player_bytes] if len(opp_buf) >= player_bytes else self.proc.read_va(opp_addr, player_bytes)

        wrow: dict = dict(
            kind='world',
            address=hex(addr),
            own=own,
            tick_candidate=_i32(w, 0x18),
            result_candidate=_i32(w, 0x1B8),
            finalized_candidate=int(w[0x1E0]),
        )
        if emit_player_keys:
            # Only the world-search modes a battle attach runs once (see command()): never on a per-tick state read.
            keys = self._read_player_keys(w)
            if keys is not None:
                wrow['player_keys'] = keys
        wrow.update(
            player_address=hex(player_addr),
            elixir_raw_candidate=_i32(player, offs['player_elixir_off']),
            clock_words=_u32_list(w, 0x10, 0x20),
            player_hand_words=_u32_list(player, offs['player_hand_words_off'], 0x38),
            player_energy_words=_u32_list(player, offs['player_energy_words_off'], 0x20),
            world_state_words=_u32_list(w, 0xF0, 0x110),
        )

        for slot in (0, 1):
            c = self._read_champion(player_addr, player, slot)
            if c is not None:
                wrow[f'champion_{slot}'] = c

        if opp_player is not None:
            wrow['opp_player_address'] = hex(opp_addr)
            wrow['opp_elixir_raw_candidate'] = _i32(opp_player, offs['player_elixir_off'])
            for slot in (0, 1):
                oc = self._read_champion(opp_addr, opp_player, slot)
                if oc is not None:
                    wrow[f'opp_champion_{slot}'] = oc

        om_addr = _u64(player, 16)
        om = prefetched.get((om_addr, 0x80))
        if om is None:
            om = self.proc.read_va(om_addr, 0x80)
        if om is not None:
            wrow['manager_words'] = _u32_list(om, 0, 0x80)

        hand_off = offs['player_hand_ptr_off']
        hn = _u32(player, hand_off + 0x0C)
        if hn == 4:
            hraw = self.proc.read_va(_u64(player, hand_off), 16)
            if hraw is not None:
                wrow['hand_slots'] = list(struct.unpack('<4I', hraw))

        queue_off = offs['player_queue_ptr_off']
        qn = _u32(player, queue_off + 0x0C)
        if 0 < qn <= 4:
            qraw = self.proc.read_va(_u64(player, queue_off), qn * 4)
            if qraw is not None:
                wrow['queue_slots'] = list(struct.unpack(f'<{qn}I', qraw))

        evo_off = offs['player_evo_ptr_off']
        if (_u32(player, evo_off + 0x0C) == 8 and _u32(player, evo_off + 0x08) == 8
                or _is_duel_count(_u32(player, evo_off + 0x0C), _u32(player, evo_off + 0x08))):
            eraw = self.proc.read_va(_u64(player, evo_off), 32)
            if eraw is not None:
                wrow['evolution_progress'] = list(struct.unpack('<8I', eraw))

        card_id_off = offs['card_id_off']
        forms_off = offs['card_forms_off']
        form_bytes = offs['form_read_bytes']
        form_cycles_off = offs['form_cycles_off']
        form_meta_off = offs['form_meta_off']
        form_meta_type_off = offs['form_meta_type_off']
        full_card_data_bytes = max(card_id_off + 0x40, forms_off + 0x10)
        deck_buf = self.proc.read_va(_u64(w, 0x88 + own * 8), 0x30)
        # A duel keeps four decks here (32 cards, empty places included). The game copies the deck of the current
        # round to the first eight places, and the hand counts from there (seen live on 2026-12-25).
        if deck_buf is not None and (_u32(deck_buf, 0x2C) == 8 and 8 <= _u32(deck_buf, 0x28) <= 16
                                     or _is_duel_count(_u32(deck_buf, 0x2C), _u32(deck_buf, 0x28))):
            if _u32(deck_buf, 0x2C) != 8:
                # The game clock runs through the whole duel. `start`: tick at which the deck of this round began to
                # be chosen; `wait`: ticks spent choosing (300 at most), then the round starts at start + wait.
                wrow['duel'] = dict(start=_i32(w, 0x1A8), wait=_i32(w, 0x19C))
            sraw = self.proc.read_va(_u64(deck_buf, 0x20), 64)
            if sraw is not None:
                slot_ptrs = struct.unpack('<8Q', sraw)
                deck_list: list[dict | None] = []
                for i in range(8):
                    slot_ptr = slot_ptrs[i]
                    if slot_ptr == 0:
                        deck_list.append(None)
                        continue
                    slot_buf = self.proc.read_va(slot_ptr, 0x40)
                    slot_head = slot_buf if slot_buf is not None else self.proc.read_va(slot_ptr, 0x20)
                    if slot_head is None:
                        deck_list.append(None)
                        continue
                    data_addr = _u64(slot_head, 0x10)
                    if data_addr == 0:
                        deck_list.append(None)
                        continue
                    # Coalesce data_head + card_words + evo_hdr into one contiguous read (560-752 B),
                    # falling back to the three smaller reads only across an unmapped page boundary.
                    data_full = self.proc.read_va(data_addr, full_card_data_bytes)
                    if data_full is not None:
                        if not self.proc.is_game_ptr(_u64(data_full, 0)):
                            deck_list.append(None)
                            continue
                        card_id = _i32(data_full, card_id_off)
                        card_words = _u32_list(data_full, card_id_off, 0x40)
                        evo_hdr = data_full[forms_off:forms_off + 0x10]
                    else:
                        data_head = self.proc.read_va(data_addr, card_id_off + 4)
                        if data_head is None or not self.proc.is_game_ptr(_u64(data_head, 0)):
                            deck_list.append(None)
                            continue
                        card_id = _i32(data_head, card_id_off)
                        card_words_buf = self.proc.read_va(data_addr + card_id_off, 0x40)
                        card_words = (
                            _u32_list(card_words_buf, 0, 0x40)
                            if card_words_buf is not None
                            else [_u32(data_head, card_id_off)] + [0] * 15
                        )
                        evo_hdr = self.proc.read_va(data_addr + forms_off, 0x10)
                    slot_words = (
                        _u32_list(slot_buf, 0x18, 0x28)
                        if slot_buf is not None
                        else _u32_list(slot_head, 0x18, 0x08) + [0] * 8
                    )
                    entry: dict = dict(
                        slot=i,
                        card_id=card_id,
                        slot_words=slot_words,
                        card_words=card_words,
                    )
                    if data_full is not None and len(data_full) >= 0x154:      # niveau et cout de cr_reader.c (172612006)
                        entry['level_raw'] = _i32(data_full, 0x20)
                        entry['cost_raw'] = _i32(data_full, 0x150)
                    if evo_hdr is not None:
                        fn = _u32(evo_hdr, 0x0C)
                        fc = _u32(evo_hdr, 0x08)
                        if fn <= fc <= 16:
                            cycles = 0
                            if fn > 0:
                                fptr = _u64(evo_hdr, 0x00)
                                fraw = self.proc.read_va(fptr, fn * 8) if fptr else None
                                if fraw is not None:
                                    for fp in struct.unpack(f'<{fn}Q', fraw):
                                        if fp == 0:
                                            continue
                                        form = self.proc.read_va(fp, form_bytes)
                                        if form is None:
                                            continue
                                        fm_ptr = _u64(form, form_meta_off)
                                        fm = self.proc.read_va(fm_ptr, form_meta_type_off + 4) if fm_ptr else None
                                        if fm is not None and _u32(fm, form_meta_type_off) == 1:
                                            cycles = int(_u32(form, form_cycles_off))
                                            entry['evolution_card_id'] = _u32(form, card_id_off)
                            entry['evolution_cycles_required'] = cycles
                    deck_list.append(entry)
                wrow['deck'] = deck_list

        rows.append(wrow)
        self._read_vector(player_addr, rows, seed_head=player[:24])
        return True

    def read_sides(self, world: int) -> list[dict] | None:
        """What tells the two players apart (local_side.py): account, cards of the deck that can be read, hand, elixir."""
        offs = self._offsets()
        w = self.proc.read_va(world, 0x100)
        if w is None:
            return None
        sides = []
        for k in (0, 8):
            ident = self.proc.read_va(_u64(w, 0x30 + k), 8)
            deck = self.proc.read_va(_u64(w, 0x88 + k), 0x30)
            player = self.proc.read_va(_u64(w, 0xE0 + k), offs['player_read_bytes'])
            if ident is None or deck is None or player is None:
                return None
            cards, count = 0, _u32(deck, 0x2C)
            if (count == 8 or _is_duel_count(count, _u32(deck, 0x28))) and _u64(deck, 0x20):
                slots = self.proc.read_va(_u64(deck, 0x20), 64)       # the deck in play is always the first eight
                if slots is None:
                    return None
                cards = sum(p != 0 for p in struct.unpack('<8Q', slots))
            hand, at = [], offs['player_hand_ptr_off']
            if _u32(player, at + 0x0C) == 4:
                raw = self.proc.read_va(_u64(player, at), 16)
                hand = [i if i < 8 else None for i in struct.unpack('<4I', raw)] if raw is not None else []
            sides.append(dict(account=_u32(ident, 0) << 32 | _u32(ident, 4), cards=cards,
                              hand=hand if any(i is not None for i in hand) else [],
                              elixir=_i32(player, offs['player_elixir_off'])))
        return sides

    def _read_deployment_queue(self, root: int, rows: list[dict], *, _retries: int = 3, prefetched=None) -> bool:
        if prefetched is None:
            prefetched = getattr(self, '_queue_prefetched', None)
            self._queue_prefetched = None
        for attempt in range(max(1, _retries)):
            pf = prefetched if (attempt == 0 and prefetched) else None
            st = pf.get((root, 0xB0)) if pf is not None else None
            if st is None:
                st = self.proc.read_va(root, 0xB0)
            if st is None:
                return False
            w_addr = _u64(st, 0xA8)
            w = pf.get((w_addr, 0xF0)) if pf is not None else None
            if w is None:
                w = self.proc.read_va(w_addr, 0xF0)
            if w is None or _u32(w, 0x60) != 2:
                if pf is not None and attempt + 1 < _retries:
                    continue
                return False
            k0 = self.proc.read_va(_u64(w, 0x30), 8)
            k1 = self.proc.read_va(_u64(w, 0x38), 8)
            if k0 is None or k1 is None or k0 == k1:
                return False
            q = self.proc.read_va(_u64(st, 0x38), 24)
            if q is None:
                return False
            n = _u32(q, 20)
            cap = _u32(q, 16)
            if n > cap or cap > 4096 or n > 32:
                return False
            ptrs: tuple[int, ...] = ()
            if n > 0:
                praw = self.proc.read_va(_u64(q, 8), n * 8)
                if praw is None:
                    return False
                ptrs = struct.unpack(f'<{n}Q', praw)
            cmds: list[bytes] = []
            cmd_ok = True
            for i in range(n):
                c = self.proc.read_va(ptrs[i], 96)
                if c is None or not self.proc.is_game_ptr(_u64(c, 0)):
                    cmd_ok = False
                    break
                cmds.append(c)
            if not cmd_ok:
                if attempt + 1 < _retries and (
                    self.proc.read_u32(root + 0x60) != _u32(st, 0x60)
                    or self.proc.read_va(_u64(st, 0x38), 24) != q
                ):
                    continue
                return False

            # Consistency re-check (exact parity with memory_probe.c:211-213)
            after = self.proc.read_u32(root + 0x60)
            q2 = self.proc.read_va(_u64(st, 0x38), 24)
            consistent = after is not None and after == _u32(st, 0x60) and q2 == q
            if consistent and n > 0:
                praw2 = self.proc.read_va(_u64(q, 8), n * 8)
                if praw2 is None or struct.unpack(f'<{n}Q', praw2) != ptrs:
                    consistent = False
                else:
                    for i in range(n):
                        if self.proc.read_va(ptrs[i], 96) != cmds[i]:
                            consistent = False
                            break
            if not consistent:
                if attempt + 1 < _retries:
                    continue
                return False
            break

        offs = self._offsets()
        cmd_x_off = offs['cmd_x_off']
        cmd_y_off = offs['cmd_y_off']
        card_id_off = offs['card_id_off']
        entries = []
        for i, c in enumerate(cmds):
            ckey = c[0x14:0x1C]
            owner = 0 if ckey == k0 else (1 if ckey == k1 else -1)
            voff = _u64(c, 0) - self.proc.libg_base
            ent: dict = dict(
                address=hex(ptrs[i]),
                vtable_offset=hex(voff),
                owner=owner,
                command_tick_candidate=_u32(c, 0x10),
                x=_i32(c, cmd_x_off),
                y=_i32(c, cmd_y_off),
            )
            if voff in self._deployment_vtables:
                c_data_ptr = _u64(c, 0x38)
                data = self.proc.read_va(c_data_ptr, 96) if c_data_ptr else None
                if data is not None and self.proc.is_game_ptr(_u64(data, 0)):
                    length = _u32(data, 0x28)
                    raw_name = None
                    if 0 < length < 8:
                        raw_name = data[0x30:0x30 + length]
                    elif 0 < length < 65:
                        c_name_ptr = _u64(data, 0x30)
                        if c_name_ptr:
                            raw_name = self.proc.read_va(c_name_ptr, length)
                    if raw_name is not None:
                        name = _valid_ascii_name(raw_name)
                        if name is not None:
                            ent['card_name'] = name
                            ent['card_id'] = _u32(data, card_id_off)
            entries.append(ent)
        rows.append(dict(kind='deployment_queue', tick=after, entries=entries))
        return True

    def _read_state(self, addr: int, own: int, rows: list[dict], *,
                    expected_world: int | None = None, expected_manager: int | None = None,
                    retries: int = 1, deadline: float | None = None,
                    emit_player_keys: bool = False) -> bool:
        b = self.proc.read_va(addr, 0x230)
        if b is None:
            return False
        w_addr = _u64(b, 0xA8)
        if expected_world is not None and w_addr != expected_world:
            return False
        m_addr = _u64(b, 0x40)
        if expected_manager is not None and m_addr != expected_manager:
            return False
        w = self.proc.read_va(w_addr, 0x200)
        if w is None:
            return False
        offs = self._offsets()
        head_bytes = offs['entity_head_bytes']
        player_bytes = offs['player_read_bytes']
        p0_addr = _u64(w, 0xE0)
        need_p0 = max(head_bytes, player_bytes) if own == 0 else head_bytes
        p = self.proc.read_va(p0_addr, need_p0)
        if p is None and need_p0 > head_bytes:
            p = self.proc.read_va(p0_addr, head_bytes)
        m = self.proc.read_va(m_addr, 0x80)
        if m is None:
            m = self.proc.read_va(m_addr, 24)
        if p is None or m is None or _u64(p, 16) != m_addr or not self.proc.is_game_ptr(_u64(m, 0)):
            return False
        if _u32(b, 0x60) > 18000 or _u32(b, 0x64) > 20000:
            return False
        attempts = max(1, retries)
        for attempt in range(attempts):
            if attempt > 0:
                if deadline is not None and time.monotonic() >= deadline:
                    return False
                self.proc.clear_cache()
                b = self.proc.read_va(addr, 0x230)
                if (
                    b is None
                    or _u64(b, 0xA8) != w_addr
                    or _u64(b, 0x40) != m_addr
                    or _u32(b, 0x60) > 18000
                    or _u32(b, 0x64) > 20000
                ):
                    return False
            mark = len(rows)
            # Only this attempt may consume the heads just validated above. Retries read afresh.
            heads = None
            queue_heads = None
            if attempt == 0:
                heads = {(w_addr, 0x200): w, (p0_addr, head_bytes): p[:head_bytes]}
                if own == 0 and len(p) >= player_bytes:
                    heads[(p0_addr, player_bytes)] = p[:player_bytes]
                if len(m) >= 0x80:
                    heads[(m_addr, 0x80)] = m[:0x80]
                queue_heads = {(addr, 0xB0): b[:0xB0], (w_addr, 0xF0): w[:0xF0]}
            if not self._read_world(w_addr, own, rows, prefetched=heads, emit_player_keys=emit_player_keys):
                del rows[mark:]
                continue
            read_queue = self.early_deployments or self.combat_fields
            if read_queue:
                self._queue_prefetched = queue_heads
                try:
                    ok = self._read_deployment_queue(addr, rows)
                finally:
                    self._queue_prefetched = None
                if not ok:
                    del rows[mark:]
                    continue
            # When the deployment queue had 0 entries, no reads occurred after its final
            # root+0x60 tick check, so that fresh tick value is already current.
            if (
                read_queue
                and len(rows) > mark
                and rows[-1].get('kind') == 'deployment_queue'
                and not rows[-1].get('entries')
                and isinstance(rows[-1].get('tick'), int)
            ):
                after = rows[-1]['tick']
            else:
                after = self.proc.read_u32(addr + 0x60)
                if after is None:
                    after = 0
            rows.append(dict(
                kind='state',
                address=hex(addr),
                tick=_u32(b, 0x60),
                tick_after=after,
                state_words=_u32_list(b, 0, 0x230),
            ))
            return True
        return False

    def _get_heap_runs(self) -> list[tuple[int, list[int]]]:
        cached = getattr(self, '_discover_runs', None)
        if cached is not None:
            return cached
        runs = self.proc.iter_heap_runs()
        if getattr(self, '_cache_discover_runs', False):
            self._discover_runs = runs
        return runs

    def _can_use_physical_stripes(self) -> bool:
        if not (callable(getattr(self.phys, 'read_gpa_into', None)) and callable(getattr(self.phys, 'regions', None))):
            return False
        read_run = getattr(self.proc, 'read_page_run', None)
        return getattr(read_run, '__func__', None) is GuestProcessMemory.read_page_run

    def _plan_physical_stripes(
        self,
        runs: list[tuple[int, list[int]]],
    ) -> list[tuple[int, int, np.ndarray, np.ndarray, np.ndarray, bool, np.ndarray, bool]] | None:
        """Group guest heap pages into GPA-sorted contiguous physical read stripes.

        Android/MuMu guest heaps fragment across physical 4 KiB pages, so reading in guest-VA
        order issues ~100k+ cross-process ReadProcessMemory syscalls per pass (taking 4-10s on
        VBS/HVCI or slower Windows hosts). Coalescing nearby heap GPAs within committed host
        regions reduces syscalls by ~100-300x while strictly skipping non-heap gap pages during
        hit inspection and preserving exact Clash Royale heap byte accounting and virtual-run bounds.
        """
        cached = getattr(self, '_discover_stripes', None)
        if cached is not None:
            return cached
        if not self._can_use_physical_stripes():
            return None
        regions = self.phys.regions()
        if not regions:
            return None
        cached_arrays = getattr(self.proc, '_last_heap_arrays', None)
        if isinstance(cached_arrays, tuple) and cached_arrays and cached_arrays[0] is runs:
            _, all_vas, all_gpas, all_run_ends = cached_arrays
            self.proc._last_heap_arrays = None   # used once; don't keep the page arrays alive between scans
        else:
            va_parts: list[np.ndarray] = []
            gpa_parts: list[np.ndarray] = []
            run_end_parts: list[np.ndarray] = []
            for run_va, gpas in runs:
                if not gpas:
                    continue
                cnt = len(gpas)
                va_parts.append(np.uint64(run_va) + (np.arange(cnt, dtype=np.uint64) << np.uint64(12)))
                gpa_parts.append(np.asarray(gpas, dtype=np.uint64))
                run_end_parts.append(np.full(cnt, np.uint64(run_va + cnt * PAGE_SIZE), dtype=np.uint64))
            if not gpa_parts:
                stripes: list[tuple[int, int, np.ndarray, np.ndarray, np.ndarray, bool, np.ndarray, bool]] = []
                if getattr(self, '_cache_discover_runs', False):
                    self._discover_stripes = stripes
                return stripes
            all_vas = np.concatenate(va_parts)
            all_gpas = np.concatenate(gpa_parts)
            all_run_ends = np.concatenate(run_end_parts)
        if bool(np.any(all_gpas & np.uint64(PAGE_SIZE - 1))):
            return None

        order = np.argsort(all_gpas, kind='mergesort')
        sorted_gpas = all_gpas[order]
        sorted_vas = all_vas[order]
        sorted_run_ends = all_run_ends[order]

        sorted_regs = sorted((int(r[0]), int(r[1])) for r in regions if int(r[1]) > int(r[0]))
        if not sorted_regs:
            return None
        reg_starts = np.array([r[0] for r in sorted_regs], dtype=np.uint64)
        reg_ends = np.array([r[1] for r in sorted_regs], dtype=np.uint64)
        reg_idx = np.searchsorted(reg_starts, sorted_gpas, side='right') - 1
        in_reg = reg_idx >= 0
        if in_reg.any():
            safe_idx = np.where(in_reg, reg_idx, 0)
            in_reg &= (sorted_gpas + np.uint64(PAGE_SIZE)) <= reg_ends[safe_idx]
        reg_ids = np.where(in_reg, reg_idx, -1)

        max_gap_bytes = np.uint64(STRIPE_MAX_GAP_PAGES * PAGE_SIZE)
        max_stripe_bytes = np.uint64(STRIPE_MAX_PAGES * PAGE_SIZE)
        n = int(sorted_gpas.size)
        if n > 1:
            diffs = sorted_gpas[1:] - sorted_gpas[:-1]
            split_mask = (reg_ids[1:] != reg_ids[:-1]) | (diffs > max_gap_bytes)
            breaks = np.flatnonzero(split_mask) + 1
            seg_starts = np.concatenate(([0], breaks)).tolist()
            seg_ends = np.concatenate((breaks, [n])).tolist()
        else:
            seg_starts, seg_ends = [0], [1]

        stripes = []
        for ss, se in zip(seg_starts, seg_ends):
            if int(reg_ids[ss]) < 0:
                for i in range(ss, se, STRIPE_MAX_PAGES):
                    j = min(i + STRIPE_MAX_PAGES, se)
                    stripes.append((
                        int(sorted_gpas[i]),
                        (j - i) * PAGE_SIZE,
                        sorted_gpas[i:j],
                        sorted_vas[i:j],
                        sorted_run_ends[i:j],
                        False,
                        np.arange(j - i, dtype=np.intp),
                        False,
                    ))
                continue
            seg_gpas = sorted_gpas[ss:se]
            seg_vas = sorted_vas[ss:se]
            seg_run_ends = sorted_run_ends[ss:se]
            seg_len = se - ss
            i = 0
            while i < seg_len:
                p0 = int(seg_gpas[i])
                limit_gpa = np.uint64(p0) + max_stripe_bytes
                j = int(np.searchsorted(seg_gpas, limit_gpa, side='left'))
                j = min(j, i + STRIPE_MAX_PAGES)
                if j <= i:
                    j = i + 1
                g_sl = seg_gpas[i:j]
                span_bytes = int(g_sl[-1]) - p0 + PAGE_SIZE
                # Page index of each heap page inside the stripe read; dense = the read holds no gap pages.
                rel_pages = ((g_sl - np.uint64(p0)) >> np.uint64(12)).astype(np.intp, copy=False)
                is_dense = bool(
                    rel_pages.size == (span_bytes >> 12)
                    and (rel_pages.size <= 1 or np.all(np.diff(rel_pages) == 1))
                )
                stripes.append((p0, span_bytes, g_sl, seg_vas[i:j], seg_run_ends[i:j], True, rel_pages, is_dense))
                i = j
        if getattr(self, '_cache_discover_runs', False):
            self._discover_stripes = stripes
        return stripes

    def _read_active_stripe(
        self,
        p0: int,
        span_bytes: int,
        stripe_gpas: np.ndarray,
        bulk_ok: bool,
        rel_pages: np.ndarray,
        is_dense: bool,
        stripe_buf_2d: np.ndarray,
        stripe_ptr: int,
        act_buf_2d: np.ndarray,
    ) -> tuple[np.ndarray | None, bool]:
        """Read one stripe and return its heap pages as (n_pages, 512) uint64 rows, row k = the stripe's k-th VA page.

        The gap pages the bulk read spans are dropped here (gathered into a reused buffer, or a plain view when the
        stripe has none), so the filters only see heap memory. A GPA mapped at two VAs gives two rows. Falls back
        to an exact page read if the bulk read fails.
        """
        if bulk_ok and self.phys.read_gpa_into(p0, stripe_ptr, span_bytes) == span_bytes:
            span_pages = span_bytes >> 12
            if is_dense:
                return stripe_buf_2d[:span_pages], True
            act = act_buf_2d[:int(rel_pages.size)]
            np.take(stripe_buf_2d[:span_pages], rel_pages, axis=0, out=act)
            return act, True
        data = self.proc.read_page_run(stripe_gpas.tolist())
        if data is None:
            return None, False
        n_pages = int(stripe_gpas.size)
        return np.frombuffer(data, dtype=np.uint64, count=n_pages * 512).reshape(n_pages, 512), True

    def _scan_entities(self, rows: list[dict], deadline: float | None) -> None:
        total = 0
        found = 0
        limited = 0
        start_t = time.monotonic()
        self._begin_pass(start_t, 0)
        stale = 0

        def summary(reason: int) -> dict:
            row = self._search_summary('scan', total, found, reason)
            row['candidate_cap'] = SCAN_CANDIDATE_CAP
            row['stale_skipped'] = stale
            row['planned_bytes'] = self._pass_planned()
            # The pace that sizes later attach attempts: a complete pass, or one that read a quarter of the heap
            # (a pass cut after a few MB is mostly the page-table walk and would overstate it).
            if reason == 0 or (self._pass_planned() > 0 and total * 4 >= self._pass_planned()):
                self.last_search_pace = (int(total), max(0.0, self._pass_state[5] - start_t), self._pass_planned())
            return row

        def emit_current(cand_va: int) -> bool:
            # Only an object the game's own manager vector still lists can ever be accepted (every reader
            # requires membership_matches == 1). Leftover copies of earlier battles' objects (freed, not yet
            # overwritten) fail that test: they are skipped and do not use up the candidate cap, so a long game
            # session cannot fill it with dead objects. The byte and time bounds stay.
            nonlocal stale
            if self._emit_entity(cand_va, rows, require_member=True):
                return True
            stale += 1
            return False

        libg_a = np.uint64(self.proc.libg_base)
        libg_span = np.uint64(max(0, self.proc.libg_end - self.proc.libg_base))
        # L2-cache-friendly in-place scratch buffers (256 KiB = 32,768 qwords): avoids allocating
        # ~12 MiB of temporary boolean/masked arrays per 4 MiB chunk and cuts scan CPU time ~5x.
        sub_step = 32768
        diff_buf = np.empty(sub_step, dtype=np.uint64)
        mask_buf = np.empty(sub_step, dtype=np.bool_)

        runs = self._get_heap_runs()
        if getattr(self.proc, 'unreadable_pt_pages', 0) > 0:
            rows.append(summary(4))
            return
        stripes = self._plan_physical_stripes(runs)
        self._begin_pass(start_t, _planned_bytes(runs))
        if stripes is not None:
            entity_bytes = self._offsets()['entity_read_bytes']
            stripe_buf_2d = np.empty((STRIPE_MAX_PAGES, 512), dtype=np.uint64)
            stripe_ptr = stripe_buf_2d.ctypes.data
            act_buf_2d = np.empty((STRIPE_MAX_PAGES, 512), dtype=np.uint64)
            # An entity starts with q0 = a pointer into libg and q1 = its id (low dword, 5000000..5100000).
            # Test the id first: far fewer dwords fall in that window than qwords in the libg range.
            sub32 = 65536
            diff32_buf = np.empty(sub32, dtype=np.uint32)
            mask32_buf = np.empty(sub32, dtype=np.bool_)
            lo_id = np.uint32(5000000)
            span_id = np.uint32(100000)
            for p0, span_bytes, stripe_gpas, stripe_vas, stripe_run_ends, bulk_ok, rel_pages, is_dense in stripes:
                limited = self._search_limited(total, found, SCAN_CANDIDATE_CAP, start_t, deadline)
                if limited:
                    rows.append(summary(limited))
                    return
                heap_bytes = int(stripe_gpas.size) * PAGE_SIZE
                if heap_bytes > SEARCH_BYTES - total:
                    rows.append(summary(1))
                    return
                act, ok = self._read_active_stripe(
                    p0, span_bytes, stripe_gpas, bulk_ok, rel_pages, is_dense,
                    stripe_buf_2d, stripe_ptr, act_buf_2d,
                )
                if not ok:
                    rows.append(summary(4))
                    return
                total += heap_bytes
                if libg_span == 0 or act.size == 0:
                    continue
                act_q = act.ravel()
                u32 = act_q.view(np.uint32)
                n32 = int(u32.size)
                for s in range(0, n32, sub32):
                    e = min(s + sub32, n32)
                    n_v = e - s
                    tmp32 = diff32_buf[:n_v]
                    msk32 = mask32_buf[:n_v]
                    np.subtract(u32[s:e], lo_id, out=tmp32)
                    np.less_equal(tmp32, span_id, out=msk32)
                    if not msk32.any():
                        continue
                    pos = np.flatnonzero(msk32) + s
                    # A low dword, and not in a page's first qword (that q0 sits on another page: seam case below).
                    pos = pos[((pos & 1) == 0) & ((pos & 1023) != 0)]
                    if not pos.size:
                        continue
                    idx0 = (pos >> 1) - 1
                    good = np.subtract(act_q[idx0], libg_a) < libg_span
                    if not good.any():
                        continue
                    for idx in idx0[good].tolist():
                        now = time.monotonic()
                        if self._over_time(now, start_t, deadline, total):
                            rows.append(summary(3))
                            return
                        rp = idx >> 9
                        off_b = (idx & 511) << 3
                        cand_va = int(stripe_vas[rp]) + off_b
                        run_end = int(stripe_run_ends[rp])
                        if cand_va + entity_bytes > run_end:
                            continue
                        if emit_current(cand_va):
                            found += 1
                            if found >= SCAN_CANDIDATE_CAP:
                                rows.append(summary(2))
                                return
                # q0 in a page's last qword: q1 is on the next VA page.
                seam_ok = np.subtract(act[:, 511], libg_a) < libg_span
                if seam_ok.any():
                    for rp in np.flatnonzero(seam_ok).tolist():
                        now = time.monotonic()
                        if self._over_time(now, start_t, deadline, total):
                            rows.append(summary(3))
                            return
                        cand_va = int(stripe_vas[rp]) + 4088
                        run_end = int(stripe_run_ends[rp])
                        if cand_va + entity_bytes > run_end:
                            continue
                        q1 = self.proc.read_u64(cand_va + 8)
                        if q1 is None:
                            continue
                        cid = q1 & 0xFFFFFFFF
                        if 5000000 <= cid <= 5100000 and emit_current(cand_va):
                            found += 1
                            if found >= SCAN_CANDIDATE_CAP:
                                rows.append(summary(2))
                                return
            now = time.monotonic()
            if not limited and (self._over_time(now, start_t, deadline, total)):
                limited = 3
            rows.append(summary(limited))
            return
        for run_va, gpas in runs:
            # Process in up to 4 MiB chunks to keep memory bounded and respect caps.
            pages_per_chunk = 1024
            for p_idx in range(0, len(gpas), pages_per_chunk):
                limited = self._search_limited(total, found, SCAN_CANDIDATE_CAP, start_t, deadline)
                if limited:
                    rows.append(summary(limited))
                    return
                sub_gpas = gpas[p_idx:p_idx + pages_per_chunk + 1]  # +1 page overlap for entity struct
                data = self.proc.read_page_run(sub_gpas)
                if data is None:
                    # Try reading without overlap page if tail failed
                    sub_gpas = gpas[p_idx:p_idx + pages_per_chunk]
                    data = self.proc.read_page_run(sub_gpas)
                    if data is None:
                        limited = 4
                        rows.append(summary(limited))
                        return
                core_bytes = min(len(gpas) - p_idx, pages_per_chunk) * PAGE_SIZE
                if core_bytes > SEARCH_BYTES - total:
                    rows.append(summary(1))
                    return
                total += core_bytes

                entity_bytes = self._offsets()['entity_read_bytes']
                if len(data) < entity_bytes or libg_span == 0:
                    continue
                n_q = (len(data) - entity_bytes) // 8 + 1
                max_q = min(n_q, core_bytes // 8)
                if max_q <= 0:
                    continue
                # Vectorized 2-stage NumPy scan: q0 in [libg_base, libg_end) AND u32 at +8 in [5000000, 5100000].
                qwords = np.frombuffer(data, dtype=np.uint64, count=max_q + 1)
                chunk_va = run_va + p_idx * PAGE_SIZE
                for s in range(0, max_q, sub_step):
                    e = min(s + sub_step, max_q)
                    n_v = e - s
                    tmp = diff_buf[:n_v]
                    msk = mask_buf[:n_v]
                    np.subtract(qwords[s:e], libg_a, out=tmp)
                    np.less(tmp, libg_span, out=msk)
                    if not msk.any():
                        continue
                    cand = np.flatnonzero(msk) + s
                    ids = qwords[cand + 1] & np.uint64(0xFFFFFFFF)
                    hits = cand[(ids >= 5000000) & (ids <= 5100000)]
                    for idx in hits:
                        # Dead candidates are not capped, so the time bound is checked for each one.
                        now = time.monotonic()
                        if self._over_time(now, start_t, deadline, total):
                            rows.append(summary(3))
                            return
                        cand_va = chunk_va + int(idx) * 8
                        if emit_current(cand_va):
                            found += 1
                            if found >= SCAN_CANDIDATE_CAP:
                                limited = 2
                                rows.append(summary(limited))
                                return
        rows.append(summary(limited))

    @staticmethod
    def _world_candidates(rows: list[dict]) -> list[dict]:
        worlds = [r for r in rows if r.get('kind') == 'world']
        if len(worlds) > 1:
            with_deck = [r for r in worlds if isinstance(r.get('deck'), list) and len(r['deck']) == 8]
            if len(with_deck) == 1:
                return with_deck
        return worlds

    def _link_world(self, seed: int, own: int, rows: list[dict], deadline: float | None) -> bool:
        """worldstate without a heap pass: the battle's object manager, which every battle object points at
        (+0x10), also holds the battle's state root (MANAGER_STATE_OFF) and world (MANAGER_WORLD_OFF).

        Accepted only when every link the heap search relies on holds: the world points back at the seed king
        (+0xE0 + side * 8), the state points at the manager (+0x40) and the world (+0xA8), and _read_world /
        _read_state accept both exactly as for a heap hit. Then rows get what _find_world(find_state=True) gives for
        that world and state (world rows, worldscan summary, state rows, statefind summary; the summaries carry
        via='manager_link' and no scanned bytes) and True is returned. Otherwise rows stay untouched and False is
        returned, so the caller runs the heap search as before.
        """
        start_t = time.monotonic()
        offs = self._offsets()
        b = self.proc.read_va(seed, offs['entity_head_bytes'])
        if b is None or _u32(b, offs['entity_x_off']) != 9000 or _u32(b, offs['entity_side_off']) > 1:
            return False
        target_off = 0xE0 + _u32(b, offs['entity_side_off']) * 8
        manager = _u64(b, 0x10)
        link = self.proc.read_va(manager + MANAGER_STATE_OFF, MANAGER_WORLD_OFF - MANAGER_STATE_OFF + 8) if manager else None
        if link is None:
            return False
        root = _u64(link, 0)
        world = _u64(link, MANAGER_WORLD_OFF - MANAGER_STATE_OFF)
        if root < 0x40 or world <= target_off:
            return False
        if (self.proc.read_u64(world + target_off) != seed or self.proc.read_u64(root + 0x40) != manager
                or self.proc.read_u64(root + 0xA8) != world):
            return False
        world_rows: list[dict] = []
        if not self._read_world(world, own, world_rows, emit_player_keys=True) or len(self._world_candidates(world_rows)) != 1:
            return False
        candidate: list[dict] = []
        eff_deadline = min(deadline, start_t + self._pass_cap()) if deadline is not None else start_t + self._pass_cap()
        if not self._read_state(root, own, candidate, expected_world=world, expected_manager=manager,
                                retries=3, deadline=eff_deadline, emit_player_keys=True):
            return False
        if self.proc.read_u64(seed + 0x10) != manager:
            return False
        rows.extend(world_rows)
        rows.append(dict(self._search_summary('worldscan', 0, 1, 0), via='manager_link'))
        rows.extend(candidate)
        rows.append(dict(self._search_summary('statefind', 0, 1, 0), via='manager_link'))
        return True

    def _find_world(self, seed: int, own: int, rows: list[dict], deadline: float | None,
                    *, find_state: bool = False) -> int:
        total = 0
        raw_found = 0
        deck_found = 0
        manager = 0
        state_limit = 0
        state_candidates: list[tuple[int, list[dict]]] = []
        start_t = time.monotonic()
        self._begin_pass(start_t, 0)

        def world_limited() -> int:
            lim = self._search_limited(total, deck_found, WORLDSCAN_DECK_CAP, start_t, deadline)
            if not lim and raw_found >= WORLDSCAN_RAW_CAP:
                return 2
            return lim

        def record_world(world_va: int) -> bool:
            nonlocal raw_found, deck_found
            first = len(rows)
            if not self._read_world(world_va, own, rows, emit_player_keys=True):
                return False
            raw_found += 1
            wrow = rows[first] if len(rows) > first else None
            if (
                isinstance(wrow, dict)
                and wrow.get('kind') == 'world'
                and isinstance(wrow.get('deck'), list)
                and len(wrow['deck']) == 8
            ):
                deck_found += 1
            return deck_found >= WORLDSCAN_DECK_CAP or raw_found >= WORLDSCAN_RAW_CAP

        def finish(limited: int) -> int:
            worlds = self._world_candidates(rows)
            rows.append(self._search_summary('worldscan', total, raw_found, limited))
            if find_state:
                count = 0
                reason = limited or state_limit
                if not reason and manager and self.proc.read_u64(seed + 0x10) != manager:
                    reason = 4
                if not reason and len(worlds) == 1:
                    chosen = int(worlds[0]['address'], 16)
                    for world, candidate in state_candidates:
                        if world == chosen:
                            count += 1
                            rows.extend(candidate)
                rows.append(self._search_summary('statefind', total, count, reason))
            return raw_found

        offs = self._offsets()
        b = self.proc.read_va(seed, offs['entity_head_bytes'])
        if b is None:
            return finish(4)
        if _u32(b, offs['entity_x_off']) != 9000 or _u32(b, offs['entity_side_off']) > 1:
            return finish(0)
        target_off = 0xE0 + _u32(b, offs['entity_side_off']) * 8
        if find_state:
            manager = _u64(b, 0x10)
        # State +0x40 points at the manager shared by both players. State
        # +0xA8 points at the world, and is the slot covered by statefind.
        gap = (0xA8 - 0x40) // 8
        needle = np.uint64(seed)

        prev_end_va = -1
        prev_tail: np.ndarray | None = None
        runs = self._get_heap_runs()
        if getattr(self.proc, 'unreadable_pt_pages', 0) > 0:
            return finish(4)
        stripes = self._plan_physical_stripes(runs)
        self._begin_pass(start_t, _planned_bytes(runs))
        if stripes is not None:
            manager_u64 = np.uint64(manager) if manager else np.uint64(0)
            stripe_buf_2d = np.empty((STRIPE_MAX_PAGES, 512), dtype=np.uint64)
            stripe_ptr = stripe_buf_2d.ctypes.data
            act_buf_2d = np.empty((STRIPE_MAX_PAGES, 512), dtype=np.uint64)
            for p0, span_bytes, stripe_gpas, stripe_vas, stripe_run_ends, bulk_ok, rel_pages, is_dense in stripes:
                limited = world_limited()
                if limited:
                    return finish(limited)
                heap_bytes = int(stripe_gpas.size) * PAGE_SIZE
                if heap_bytes > SEARCH_BYTES - total:
                    return finish(1)
                act, ok = self._read_active_stripe(
                    p0, span_bytes, stripe_gpas, bulk_ok, rel_pages, is_dense,
                    stripe_buf_2d, stripe_ptr, act_buf_2d,
                )
                if not ok:
                    return finish(4)
                total += heap_bytes
                if act.size == 0:
                    continue
                act_q = act.ravel()
                w_hits = np.flatnonzero(act_q == needle)
                if w_hits.size:
                    for idx in w_hits.tolist():
                        now = time.monotonic()
                        if self._over_time(now, start_t, deadline, total):
                            return finish(3)
                        rp = idx >> 9
                        off_b = (idx & 511) << 3
                        ptr_va = int(stripe_vas[rp]) + off_b
                        if ptr_va >= target_off and record_world(ptr_va - target_off):
                            return finish(2)
                if manager and not state_limit:
                    m_hits = np.flatnonzero(act_q == manager_u64)
                    if m_hits.size:
                        for idx in m_hits.tolist():
                            now = time.monotonic()
                            if self._over_time(now, start_t, deadline, total):
                                return finish(3)
                            rp = idx >> 9
                            q_in_page = idx & 511
                            mgr_va = int(stripe_vas[rp]) + (q_in_page << 3)
                            run_end = int(stripe_run_ends[rp])
                            if mgr_va < 0x40 or mgr_va + (gap + 1) * 8 > run_end:
                                continue
                            root = mgr_va - 0x40
                            if q_in_page + gap < 512:
                                world = int(act_q[idx + gap])
                            else:
                                world = self.proc.read_u64(root + 0xA8) or 0
                            if not world or self.proc.read_u64(world + target_off) != seed:
                                continue
                            candidate: list[dict] = []
                            eff_deadline = min(deadline, start_t + self._pass_cap()) if deadline is not None else start_t + self._pass_cap()
                            if self._read_state(
                                root, own, candidate,
                                expected_world=world, expected_manager=manager,
                                retries=3, deadline=eff_deadline, emit_player_keys=True,
                            ):
                                state_candidates.append((world, candidate))
                                if len(state_candidates) >= 8:
                                    state_limit = 2
                                    break
                            elif time.monotonic() >= eff_deadline:
                                return finish(3)
            now = time.monotonic()
            return finish(3 if self._over_time(now, start_t, deadline, total) else 0)
        for run_va, gpas in runs:
            pages_per_chunk = 1024
            for p_idx in range(0, len(gpas), pages_per_chunk):
                limited = world_limited()
                if limited:
                    return finish(limited)
                sub_gpas = gpas[p_idx:p_idx + pages_per_chunk]
                data = self.proc.read_page_run(sub_gpas)
                if data is None:
                    return finish(4)
                if len(data) > SEARCH_BYTES - total:
                    return finish(1)
                total += len(data)
                qwords = np.frombuffer(data, dtype=np.uint64, count=len(data) // 8)
                hits = np.nonzero(qwords == needle)[0]
                chunk_va = run_va + p_idx * PAGE_SIZE
                for idx in hits:
                    now = time.monotonic()
                    if self._over_time(now, start_t, deadline, total):
                        return finish(3)
                    ptr_va = chunk_va + int(idx) * 8
                    if ptr_va >= target_off and record_world(ptr_va - target_off):
                        return finish(2)
                if manager and not state_limit:
                    # Only check chunk-boundary seams when this chunk directly continues the
                    # previous VA chunk (using its saved tail qwords), avoiding thousands of
                    # spurious page-table walks on every heap run's leading words.
                    seam_hits = (
                        np.flatnonzero(prev_tail == manager)
                        if prev_end_va == chunk_va and prev_tail is not None and len(prev_tail) == gap and len(qwords) >= gap
                        else np.empty(0, dtype=np.intp)
                    )
                    interior_hits = np.flatnonzero(qwords[:-gap] == manager) + gap if len(qwords) > gap else np.empty(0, dtype=np.intp)
                    hits = np.concatenate((seam_hits, interior_hits)) if seam_hits.size else interior_hits
                    for idx in hits:
                        now = time.monotonic()
                        if self._over_time(now, start_t, deadline, total):
                            return finish(3)
                        world = int(qwords[idx])
                        root = chunk_va + int(idx) * 8 - 0xA8
                        if not world or self.proc.read_u64(world + target_off) != seed:
                            continue
                        candidate: list[dict] = []
                        eff_deadline = min(deadline, start_t + self._pass_cap()) if deadline is not None else start_t + self._pass_cap()
                        if self._read_state(
                            root, own, candidate,
                            expected_world=world, expected_manager=manager,
                            retries=3, deadline=eff_deadline, emit_player_keys=True,
                        ):
                            state_candidates.append((world, candidate))
                            if len(state_candidates) >= 8:
                                state_limit = 2
                                break
                        elif time.monotonic() >= eff_deadline:
                            return finish(3)
                prev_end_va = chunk_va + len(data)
                prev_tail = qwords[-gap:].copy() if len(qwords) >= gap else None
        now = time.monotonic()
        return finish(3 if self._over_time(now, start_t, deadline, total) else 0)

    def _find_state(self, world_addr: int, own: int, rows: list[dict], deadline: float | None) -> int:
        needle = np.uint64(world_addr)
        total = 0
        found = 0
        limited = 0
        start_t = time.monotonic()
        self._begin_pass(start_t, 0)

        runs = self._get_heap_runs()
        if getattr(self.proc, 'unreadable_pt_pages', 0) > 0:
            rows.append(self._search_summary('statefind', total, found, 4))
            return found
        stripes = self._plan_physical_stripes(runs)
        self._begin_pass(start_t, _planned_bytes(runs))
        if stripes is not None:
            stripe_buf_2d = np.empty((STRIPE_MAX_PAGES, 512), dtype=np.uint64)
            stripe_ptr = stripe_buf_2d.ctypes.data
            act_buf_2d = np.empty((STRIPE_MAX_PAGES, 512), dtype=np.uint64)
            for p0, span_bytes, stripe_gpas, stripe_vas, stripe_run_ends, bulk_ok, rel_pages, is_dense in stripes:
                limited = self._search_limited(total, found, 8, start_t, deadline)
                if limited:
                    rows.append(self._search_summary('statefind', total, found, limited))
                    return found
                heap_bytes = int(stripe_gpas.size) * PAGE_SIZE
                if heap_bytes > SEARCH_BYTES - total:
                    rows.append(self._search_summary('statefind', total, found, 1))
                    return found
                act, ok = self._read_active_stripe(
                    p0, span_bytes, stripe_gpas, bulk_ok, rel_pages, is_dense,
                    stripe_buf_2d, stripe_ptr, act_buf_2d,
                )
                if not ok:
                    rows.append(self._search_summary('statefind', total, found, 4))
                    return found
                total += heap_bytes
                if act.size == 0:
                    continue
                hits = np.flatnonzero(act.ravel() == needle)
                if hits.size:
                    for idx in hits.tolist():
                        now = time.monotonic()
                        if self._over_time(now, start_t, deadline, total):
                            rows.append(self._search_summary('statefind', total, found, 3))
                            return found
                        rp = idx >> 9
                        off_b = (idx & 511) << 3
                        ptr_va = int(stripe_vas[rp]) + off_b
                        if ptr_va < 0xA8:
                            continue
                        candidate: list[dict] = []
                        eff_deadline = min(deadline, start_t + self._pass_cap()) if deadline is not None else start_t + self._pass_cap()
                        if self._read_state(
                            ptr_va - 0xA8, own, candidate,
                            expected_world=world_addr, retries=3, deadline=eff_deadline,
                        ):
                            rows.extend(candidate)
                            found += 1
                            if found >= 8:
                                rows.append(self._search_summary('statefind', total, found, 2))
                                return found
                        elif time.monotonic() >= eff_deadline:
                            rows.append(self._search_summary('statefind', total, found, 3))
                            return found
            now = time.monotonic()
            if not limited and (self._over_time(now, start_t, deadline, total)):
                limited = 3
            rows.append(self._search_summary('statefind', total, found, limited))
            return found
        for run_va, gpas in runs:
            pages_per_chunk = 1024
            for p_idx in range(0, len(gpas), pages_per_chunk):
                limited = self._search_limited(total, found, 8, start_t, deadline)
                if limited:
                    rows.append(self._search_summary('statefind', total, found, limited))
                    return found
                sub_gpas = gpas[p_idx:p_idx + pages_per_chunk]
                data = self.proc.read_page_run(sub_gpas)
                if data is None:
                    limited = 4
                    rows.append(self._search_summary('statefind', total, found, limited))
                    return found
                if len(data) > SEARCH_BYTES - total:
                    limited = 1
                    rows.append(self._search_summary('statefind', total, found, limited))
                    return found
                total += len(data)
                qwords = np.frombuffer(data, dtype=np.uint64, count=len(data) // 8)
                hits = np.nonzero(qwords == needle)[0]
                chunk_va = run_va + p_idx * PAGE_SIZE
                for idx in hits:
                    now = time.monotonic()
                    if self._over_time(now, start_t, deadline, total):
                        rows.append(self._search_summary('statefind', total, found, 3))
                        return found
                    ptr_va = chunk_va + int(idx) * 8
                    if ptr_va < 0xA8:
                        continue
                    candidate: list[dict] = []
                    eff_deadline = min(deadline, start_t + self._pass_cap()) if deadline is not None else start_t + self._pass_cap()
                    if self._read_state(
                        ptr_va - 0xA8, own, candidate,
                        expected_world=world_addr, retries=3, deadline=eff_deadline,
                    ):
                        rows.extend(candidate)
                        found += 1
                        if found >= 8:
                            limited = 2
                            rows.append(self._search_summary('statefind', total, found, limited))
                            return found
                    elif time.monotonic() >= eff_deadline:
                        rows.append(self._search_summary('statefind', total, found, 3))
                        return found
        now = time.monotonic()
        if not limited and (self._over_time(now, start_t, deadline, total)):
            limited = 3
        rows.append(self._search_summary('statefind', total, found, limited))
        return found

    # -- Public memory_state.Reader-compatible API ----------------------------

    def command(self, mode: str, address: str | int | None = None, *, deadline: float | None = None) -> dict:
        if mode not in ('scan', 'read', 'world', 'worldscan', 'state', 'statefind', 'worldstate', 'worldlink', 'vector'):
            raise ValueError('Bad mode')
        if deadline is not None and deadline <= time.monotonic():
            raise TimeoutError('Observer attachment read deadline reached')

        started = fine_clock.now_ns()
        # Objects spawned since the last read (a hero, Graveyard skeletons, new troops) live on pages
        # the guest mapped after the page tables and TLB were cached. A stale "not present" entry made
        # their health component unreadable, so they lost hp and the champion check rejected the
        # world. Re-read the guest tables for every command (cheap); the guest keeps changing them.
        # The host map costs ~45 ms, so snapshots refresh it only on a miss (see read_gpa). Scans refresh it first.
        # Only a battle attach (discover) may skip it, when the backend reports every guest RAM allocation fully
        # committed: a refresh can't add anything then, and a page decommitted since shows up as a failed read
        # (refresh on miss, which also clears the flag), costing at most one attach attempt. The lobby check and
        # every other scan always refresh: a stale map there turns a decommitted page into a failed check.
        if (mode in ('scan', 'worldscan', 'statefind', 'worldstate') and getattr(self, '_discover_runs', None) is None
                and not (getattr(self, '_cache_discover_runs', False) and getattr(self.phys, '_fully_committed', False))):
            self.phys.refresh_regions()
        self.proc.clear_cache()

        if not self.proc.verify_alive():
            raise ValueError('Process generation changed')

        addr_int: int | None = None
        if address is not None:
            addr_int = int(address, 16) if isinstance(address, str) else int(address)

        rows: list[dict] = [dict(kind='process', start_ticks=self.process_start)]
        if mode == 'scan':
            self._scan_entities(rows, deadline)
        elif mode == 'read':
            if addr_int is None or not self._emit_entity(addr_int, rows):
                raise RuntimeError('Command failed (6): read failed')
        elif mode == 'vector':
            if addr_int is None or not self._read_vector(addr_int, rows):
                raise RuntimeError('Command failed (6): vector failed')
        elif mode == 'world':
            if addr_int is None or not self._read_world(addr_int, self.own, rows, emit_player_keys=True):
                raise RuntimeError('Command failed (6): world failed')
        elif mode in ('worldscan', 'worldstate'):
            if addr_int is None:
                raise ValueError('Missing seed address for world search')
            self._find_world(addr_int, self.own, rows, deadline, find_state=mode == 'worldstate')
        elif mode == 'worldlink':
            if addr_int is None:
                raise ValueError('Missing seed address for world link')
            self._link_world(addr_int, self.own, rows, deadline)
        elif mode == 'statefind':
            if addr_int is None:
                raise ValueError('Missing world address for statefind')
            self._find_state(addr_int, self.own, rows, deadline)
        elif mode == 'state':
            if addr_int is None or not self._read_state(addr_int, self.own, rows):
                raise ValueError('Native observation was incomplete; discard snapshot')

        return dict(
            pid=int(self.pid),
            serial=f'pc-host-ram:{self.phys.backend_name}:{self.phys.host_pid}',
            game_version=self.game_version,
            abi=self.abi,
            process_start=self.process_start,
            started_ns=started,
            ended_ns=fine_clock.now_ns(),
            rows=rows,
        )

    def preflight(self) -> dict:
        """Verify complete host-RAM heap scan with headroom (lobby need not have kings). A slow PC's search may run
        past SEARCH_SECONDS while it keeps moving (adaptive, up to LOBBY_SEARCH_SECONDS_MAX, a margin under what an
        attach is sized for); it must still finish complete."""
        previous = (self.adaptive_search, self.search_ceiling)
        self.adaptive_search, self.search_ceiling = True, LOBBY_SEARCH_SECONDS_MAX
        try:
            return self._preflight()
        finally:
            self.adaptive_search, self.search_ceiling = previous

    def _preflight(self) -> dict:
        from .memory_state import search_progress, slow_search_advice, verify_search
        def _mapped_bytes() -> int | None:
            fn = getattr(self.phys, 'regions', None)
            if not callable(fn):
                return None
            regs = fn()
            if not isinstance(regs, (list, tuple)):
                return None
            return sum(int(e) - int(s) for s, e, _ in regs)
        def _proc_counter(name: str) -> int:
            val = getattr(self.proc, name, 0)
            return val if isinstance(val, int) else 0
        scan = None
        last_read_err: ValueError | None = None
        baseline_bytes: int | None = None
        baseline_unmapped: int | None = None
        # Each attempt may use the adaptive ceiling; read_failed retries all share one bound.
        preflight_end = time.monotonic() + LOBBY_SEARCH_SECONDS_MAX + 15.0
        for attempt in range(3):
            # A read_failed retry without a full plain search's time left reports the read failure, not a slow PC.
            if attempt and last_read_err is not None and time.monotonic() >= preflight_end - SEARCH_SECONDS:
                raise ValueError(str(last_read_err) + search_progress(scan, 'scan')) from last_read_err
            scan = self.command('scan', deadline=min(time.monotonic() + LOBBY_SEARCH_SECONDS_MAX, preflight_end))
            try:
                verify_search(scan, 'scan')
                break
            except ValueError as ex:
                if '(scan: read_failed)' not in str(ex) or attempt >= 2:
                    raise ValueError(str(ex) + search_progress(scan, 'scan') + slow_search_advice(ex)) from ex
                if last_read_err is None:
                    last_read_err = ex
                    baseline_bytes = _mapped_bytes()
                if baseline_unmapped is None and _proc_counter('unreadable_pt_pages') == 0:
                    baseline_unmapped = _proc_counter('unmapped_heap_pages')
                if hasattr(self.phys, 'refresh_regions'):
                    try:
                        self.phys.refresh_regions()
                    except Exception:
                        pass
                new_bytes = _mapped_bytes()
                if baseline_bytes is not None and new_bytes is not None and (new_bytes == 0 or new_bytes < baseline_bytes):
                    raise
                if hasattr(self.proc, 'clear_cache'):
                    try:
                        self.proc.clear_cache()
                    except Exception:
                        pass
                time.sleep(0.25)
        summary = next(r for r in scan['rows'] if r.get('kind') == 'search_summary')
        used, limit = summary.get('scanned_bytes'), summary.get('byte_limit')
        if type(used) is not int or type(limit) is not int or not 0 <= used <= limit:
            raise ValueError('Observer search capacity could not be verified. No matchmaking started.')
        # Always fail closed (including attempt 0) if any page-table page was unreadable or scan covered 0 bytes.
        if _proc_counter('unreadable_pt_pages') > 0 or used <= 0:
            raise last_read_err or ValueError('Observer search incomplete (scan: read_failed). No battle identity accepted.')
        if last_read_err is not None:
            # Post-retry fail-closed checks (outside retry loop): reject if mapped RAM shrank inside
            # command()'s own refresh or if additional heap pages became unmapped.
            post_bytes = _mapped_bytes()
            if baseline_bytes is not None and post_bytes is not None and (post_bytes == 0 or post_bytes < baseline_bytes):
                raise last_read_err
            if baseline_unmapped is not None and _proc_counter('unmapped_heap_pages') > baseline_unmapped:
                raise last_read_err
        if limit - used < 128 * 1024 * 1024:
            raise ValueError('Observer search is too close to its limit for another battle. Close and reopen Clash Royale, then check again. No matchmaking started.')
        return dict(
            complete=True,
            scanned_bytes=used,
            byte_limit=limit,
            headroom_bytes=limit - used,
            process_start=scan.get('process_start'),
            source='windows-pc-host-ram',
            host_pid=self.phys.host_pid,
            cr3=hex(self.target.cr3),
            libg_base=hex(self.target.libg.base),
            scan_ms=round((scan['ended_ns'] - scan['started_ns']) / 1e6, 2),
        )

    def discover(self, *, deadline: float | None = None) -> dict:
        from .memory_state import split_world_state, verify_search
        self.discovery_report = {}
        self._cache_discover_runs = True
        self._discover_runs = None
        self._discover_stripes = None
        previous_adaptive = (self.adaptive_search, self.search_ceiling)
        # A battle attach: a moving pass may run to the attempt's own deadline (sized from this PC's pace, at most
        # HOST_RAM_ATTEMPT_MAX_SECONDS). No deadline (survey tools): the fixed 12 s rule, as before.
        self.adaptive_search = deadline is not None
        self.search_ceiling = HOST_RAM_ATTEMPT_MAX_SECONDS
        try:
            scan = self.command('scan', deadline=deadline)
            self.discovery_report['scan'] = scan
            verify_search(scan, 'scan')
            kings = [r for r in scan['rows'] if r.get('data_name_candidate') in KING_TOWERS and r.get('membership_matches') == 1]
            if len(kings) != 2:
                raise ValueError(f'Expected exactly two current kings, saw {len(kings)}')
            # The world and state by the manager's own pointers (a few reads); the heap search when they don't check out.
            combined = self.command('worldlink', kings[0]['address'], deadline=deadline)
            if not any(r.get('kind') == 'search_summary' for r in combined['rows']):
                combined = self.command('worldstate', kings[0]['address'], deadline=deadline)
            worlds, states = split_world_state(combined)
            self.discovery_report.update(world=worlds, state=states)
            verify_search(combined, 'worldscan')
            ws = self._world_candidates(worlds['rows'])
            if len(ws) != 1:
                raise ValueError(f'Ambiguous world: {len(ws)}')
            verify_search(combined, 'statefind')
            ss = [r for r in states['rows'] if r.get('kind') == 'state']
            if not ss and (deadline is None or time.monotonic() < deadline):
                # Re-walk fresh guest page tables in case the state manager was mapped or
                # moved after scan cached _discover_runs.
                self._discover_runs = None
                self._discover_stripes = None
                fresh_states = self.command('statefind', ws[0]['address'], deadline=deadline)
                self.discovery_report['state'] = fresh_states
                verify_search(fresh_states, 'statefind')
                states = fresh_states
                ss = [r for r in states['rows'] if r.get('kind') == 'state']
            if len(ss) != 1:
                raise ValueError(f'Ambiguous state manager: {len(ss)}')
            return dict(scan=scan, world=worlds, state=states, address=ss[0]['address'])
        finally:
            self.adaptive_search, self.search_ceiling = previous_adaptive
            self._cache_discover_runs = False
            self._discover_runs = None
            self._discover_stripes = None


def main() -> None:
    p = argparse.ArgumentParser(description='Read-only Windows host-PC RAM probe for Clash Royale (Google Play Games).')
    p.add_argument('--list-processes', action='store_true', help='List active guest Android processes via CR3 page tables.')
    p.add_argument('--probe', action='store_true', help='Attach to Clash Royale in crosvm.exe and run preflight + optional discover.')
    p.add_argument('--discover', action='store_true', help='Attempt live battle discovery (scan -> worldscan -> statefind) and benchmark state reads.')
    p.add_argument('--pattern', help='Run a raw byte signature scan (e.g. "7F 45 4C 46 02 01 ?? ??").')
    p.add_argument('--scope', default='libg', choices=('libg', 'heap', 'physical'))
    p.add_argument('--pid', type=int, default=None, help='Explicit crosvm.exe PID.')
    args = p.parse_args()

    if args.list_processes:
        with CrosvmPhysicalMemory(args.pid) as phys:
            procs = list_guest_processes(phys)
            print(json.dumps(dict(host_pid=phys.host_pid, regions=len(phys.regions()), process_count=len(procs), processes=procs[:25]), indent=2))
        return

    if args.pattern and args.scope == 'physical':
        with CrosvmPhysicalMemory(args.pid) as phys:
            t0 = time.perf_counter()
            hits = RawSignatureScanner(phys).scan(args.pattern, scope='physical')
            print(json.dumps(dict(host_pid=phys.host_pid, scope='physical', elapsed_ms=round((time.perf_counter() - t0) * 1000, 1), hits=[hex(h) for h in hits]), indent=2))
        return

    with PCMemoryReader(phys=CrosvmPhysicalMemory(args.pid)) as reader:
        if args.pattern:
            t0 = time.perf_counter()
            hits = reader.scanner.scan(args.pattern, scope=args.scope)
            print(json.dumps(dict(scope=args.scope, elapsed_ms=round((time.perf_counter() - t0) * 1000, 1), hits=[hex(h) for h in hits]), indent=2))
            return

        report: dict = dict(
            host_pid=reader.phys.host_pid,
            cr3=hex(reader.target.cr3),
            libg_base=hex(reader.target.libg.base),
            libg_size=reader.target.libg.end - reader.target.libg.base,
            soname=reader.target.libg.soname,
            build_id=reader.target.libg.build_id,
            detected_version=reader.game_version,
        )
        try:
            report['build'] = reader.verify_build()
        except Exception as ex:
            report['build_error'] = str(ex)
        report['preflight'] = reader.preflight()
        if args.discover:
            t0 = time.perf_counter()
            disc = reader.discover()
            report['discover_ms'] = round((time.perf_counter() - t0) * 1000, 1)
            report['state_address'] = disc['address']
            t1 = time.perf_counter()
            snap = reader.command('state', disc['address'])
            report['state_read_ms'] = round((time.perf_counter() - t1) * 1000, 2)
            st = next((r for r in snap['rows'] if r.get('kind') == 'state'), {})
            w = next((r for r in snap['rows'] if r.get('kind') == 'world'), {})
            report['sample'] = dict(
                tick=st.get('tick'),
                elixir=w.get('elixir_raw_candidate'),
                hand=w.get('hand_slots'),
                entities=sum(1 for r in snap['rows'] if r.get('candidate')),
            )
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
