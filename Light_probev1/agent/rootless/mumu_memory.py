"""Read-only Windows host RAM backend for Clash Royale running in MuMu Player.

MuMu's Android VM is MuMuVMMHeadless.exe (a VirtualBox-based hypervisor). It keeps the guest's RAM in two
large private blocks of its own process: the first holds guest-physical 0 up to the PCI hole, the second
holds everything from 4 GiB. With that mapping the same guest page-table walk that reads Google Play Games
(pc_memory.PCMemoryReader) finds com.supercell.clashroyale and reads the same schema: no ADB, no Android
root, no injection, and nothing is ever written. Layout calibrated on MuMu Player 12 with Android 12 and
Clash Royale build 160635013 (2026-11-23).
"""
from __future__ import annotations

import bisect
import ctypes
import threading
import os
import re
import time
from dataclasses import dataclass

if os.name == 'nt':
    from ctypes import wintypes

from .pc_memory import (
    PhysicalMemoryBackend, READ_ONLY_ACCESS, MEM_COMMIT, list_processes_by_name,
    discover_process_cr3s,
)

# Dedicated headless VMs first (Android 12 VBox 6.1 / 15 headless), then in-process MuMuNxDevice.exe
# (Android 15 VBox 7.2 hosts the guest VM in-process inside MuMuNxDevice.exe).
MUMU_VM_PROCESSES = ('MuMuVMMHeadless.exe', 'MuMuNxHeadless.exe', 'MuMuNxDevice.exe')
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_COMMAND_LINE_INFORMATION = 60


def process_command_line(pid: int) -> str | None:
    """A process's command line (Windows 8.1+), or None when it cannot be read."""
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    ntdll = ctypes.WinDLL('ntdll')
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                ctypes.POINTER(wintypes.ULONG)]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.ULONG(0)
        ntdll.NtQueryInformationProcess(handle, PROCESS_COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if ntdll.NtQueryInformationProcess(handle, PROCESS_COMMAND_LINE_INFORMATION, buffer, size, ctypes.byref(size)) != 0:
            return None
        length = int.from_bytes(buffer.raw[0:2], 'little')       # UNICODE_STRING.Length, bytes
        pointer = int.from_bytes(buffer.raw[8:16], 'little')     # UNICODE_STRING.Buffer (points into this buffer)
        offset = pointer - ctypes.addressof(buffer)
        if not 0 <= offset <= size.value - length:
            return None
        return buffer.raw[offset:offset + length].decode('utf-16-le', 'replace')
    finally:
        k32.CloseHandle(handle)


def _is_android_12_ui_process(exe_name: str, command_line: str | None) -> bool:
    """On Android 12, MuMuNxDevice.exe is only the window shell (MuMuVMMHeadless.exe hosts the VM)."""
    if exe_name.lower() != 'mumunxdevice.exe' or not command_line:
        return False
    low = command_line.lower()
    return '\\12.0\\' in low or '/12.0/' in low or '-12.0-' in low


def _ordered_mumu_vm_entries(command_line=None) -> list[tuple[int, int]]:
    """Return candidate (pid, rank) pairs with headless VMs ahead of in-process MuMuNxDevice.exe,
    filtering out Android 12 MuMuNxDevice.exe window processes that never own guest RAM."""
    if command_line is None:
        command_line = process_command_line
    rank = {name.lower(): idx for idx, name in enumerate(MUMU_VM_PROCESSES)}
    found = list_processes_by_name(MUMU_VM_PROCESSES)
    entries: list[tuple[int, int]] = []
    for pid, name in sorted(found, key=lambda item: rank.get(str(item[1]).lower(), len(rank))):
        exe = str(name)
        if exe.lower() == 'mumunxdevice.exe' and _is_android_12_ui_process(exe, command_line(pid)):
            continue
        entries.append((pid, rank.get(exe.lower(), len(rank))))
    return entries


def _ordered_mumu_vm_pids(command_line=None) -> list[int]:
    """Return candidate MuMu VM PIDs with dedicated headless VMs ranked ahead of MuMuNxDevice.exe."""
    return [pid for pid, _ in _ordered_mumu_vm_entries(command_line)]


def instance_of_vm_command_line(command_line: str | None) -> int | None:
    """Return the MuMu instance index from a VM/device process command line:
    --comment MuMuPlayerGlobal-12.0-<index>, --vm MuMuPlayerGlobal-15.0-<index>, or -v <index>."""
    if not command_line:
        return None
    for pattern in (
        r'--(?:comment|vm)\s+"?[^\s"]*?-(\d+)(?=["\s]|$)',
        r'(?:^|\s)(?:-v|--vmindex)\s+(\d+)(?=\s|$)',
    ):
        match = re.search(pattern, command_line)
        if match:
            return int(match.group(1))
    return None


def vm_pids_for_instance(index: int | None, pids: list[int], command_line=None) -> list[int]:
    """Keep only the VM processes of MuMu instance ``index``. With several instances running, the RAM reader must
    read the instance the app is controlling, not whichever VM happens to be listed first."""
    if index is None:
        return pids
    if command_line is None:
        command_line = process_command_line
    parsed = [(pid, instance_of_vm_command_line(command_line(pid))) for pid in pids]
    owned = [pid for pid, inst in parsed if inst == int(index)]
    if owned:
        return owned
    if len(pids) == 1 and parsed[0][1] is None:
        return pids                                   # one VM whose command line cannot be read: nothing to confuse
    raise RuntimeError(f'MuMu instance {index} is not running its Android VM. Start that instance in MuMu Player '
                       f'(other running instances are not used).')
HIGH_RAM_GPA_BASE = 0x100000000          # guest RAM above the 32-bit PCI hole starts at 4 GiB
LOW_RAM_GPA_LEAD = 0x200000            # the guest's first 2 MiB sit in a small allocation of their own; the big low block starts after
MIN_GUEST_RAM = 1 << 30                  # primary low-RAM block must be at least 1 GiB (rules out non-VM processes)
MIN_SECONDARY_GUEST_RAM = 256 << 20      # 4 GiB VMs split ~3518 MiB low + 576 MiB high; VMM buffers stay <= ~128 MiB
MEM_PRIVATE = 0x20000
WRITABLE = 0x04 | 0x08 | 0x40 | 0x80     # PAGE_READWRITE / WRITECOPY / EXECUTE_READWRITE / EXECUTE_WRITECOPY


if os.name == 'nt':
    class _MBI(ctypes.Structure):
        _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p), ('AllocationProtect', wintypes.DWORD),
                    ('PartitionId', wintypes.WORD), ('RegionSize', ctypes.c_size_t), ('State', wintypes.DWORD),
                    ('Protect', wintypes.DWORD), ('Type', wintypes.DWORD)]


@dataclass(frozen=True)
class Block:
    base: int                              # AllocationBase in the VM process
    parts: tuple[tuple[int, int], ...]     # committed writable (host address, size) pieces

    @property
    def size(self) -> int:
        return sum(size for _, size in self.parts)


def guest_ram_blocks(query_regions) -> list[Block]:
    """The VM process's guest RAM allocations, largest block first (low-RAM block first for <= 6 GiB VMs).

    `query_regions` yields (base, allocation_base, size, state, protect, type) for every region.
    Requires at least one primary block >= MIN_GUEST_RAM (1 GiB), and retains secondary high-RAM
    blocks >= MIN_SECONDARY_GUEST_RAM (256 MiB) so 4 GiB VMs (3518 MiB low + 576 MiB high) keep all RAM."""
    grouped: dict[int, list[tuple[int, int]]] = {}
    for base, allocation, size, state, protect, kind in query_regions:
        if state == MEM_COMMIT and kind == MEM_PRIVATE and protect & WRITABLE and allocation:
            grouped.setdefault(allocation, []).append((base, size))
    blocks = [Block(allocation, tuple(sorted(parts))) for allocation, parts in grouped.items()]
    if not any(b.size >= MIN_GUEST_RAM for b in blocks):
        return []
    return sorted((b for b in blocks if b.size >= MIN_SECONDARY_GUEST_RAM), key=lambda b: (-b.size, b.base))


def _candidate_layouts_with_starts(blocks: list[Block]) -> list[tuple[list[tuple[int, int, int]], tuple[tuple[int, int], ...]]]:
    orders = [blocks]
    if len(blocks) >= 2:
        orders.append([blocks[1], blocks[0], *blocks[2:]])
    layouts: list[tuple[list[tuple[int, int, int]], tuple[tuple[int, int], ...]]] = []
    for order in orders:
        for lead in (LOW_RAM_GPA_LEAD, 0):
            regions: list[tuple[int, int, int]] = []
            block_starts: list[tuple[int, int]] = []
            for index, block in enumerate(order):
                start = lead if index == 0 else HIGH_RAM_GPA_BASE + sum(b.size for b in order[1:index])
                block_starts.append((block.base, start))
                for base, size in block.parts:
                    gpa = start + (base - block.base)
                    regions.append((gpa, gpa + size, base))
            layouts.append((sorted(regions), tuple(block_starts)))
    return layouts


def candidate_layouts(blocks: list[Block]) -> list[list[tuple[int, int, int]]]:
    """Possible guest-physical maps as sorted (gpa_start, gpa_end, host_address) lists.

    The first block is low RAM and the rest follow from 4 GiB. Low RAM's big block starts 2 MiB into the guest (live
    check 2026-11-23: every game data object read from low RAM sat exactly 2 MiB away when the block was put at
    guest 0), so that map comes first and the start-at-zero map is the fallback. The two-block swap is also offered,
    because the order of the two allocations in the host address space is not guaranteed."""
    return [regions for regions, _ in _candidate_layouts_with_starts(blocks)]


def layout_is_plausible(signature) -> bool:
    """A right map shows a clear shared kernel PML4 entry; a wrong one produces an all-ones or empty check value."""
    return signature.pml4_count >= 20 and signature.check_val not in (0, 0xFFFFFFFFFFFFFFFF)


class MuMuPhysicalMemory(PhysicalMemoryBackend):
    """Guest-physical reads from MuMu's VM process through read-only ReadProcessMemory."""

    def __init__(self, pid: int | None = None, index: int | None = None):
        # A private kernel32 binding: the argument types set below must not leak into pc_memory's own calls.
        self._k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self.backend_name = 'mumu-host-ram'
        self._handle: int | None = None
        self.host_pid = 0
        self._map: tuple[list[tuple[int, int, int]], list[int]] = ([], [])
        self._block_starts: tuple[tuple[int, int], ...] = ()
        self._fully_committed: bool = False
        self._last_refresh: float = 0.0
        self._got = ctypes.c_size_t()
        self._got_ref = ctypes.byref(self._got)
        self._rpm = self._k32.ReadProcessMemory
        self._read_buffers = threading.local()
        self._attach(pid, index)

    def _snapshot(self) -> tuple[list[tuple[int, int, int]], list[int]]:
        snap = self.__dict__.get('_map')
        if snap is not None:
            return snap
        regs = self.__dict__.get('_regions', [])
        return regs, self.__dict__.get('_starts', [r[0] for r in regs])

    @property
    def _regions(self) -> list[tuple[int, int, int]]:
        return self._snapshot()[0]

    @_regions.setter
    def _regions(self, regions: list[tuple[int, int, int]]) -> None:
        self._map = (regions, [r[0] for r in regions])

    @property
    def _starts(self) -> list[int]:
        return self._snapshot()[1]

    @_starts.setter
    def _starts(self, starts: list[int]) -> None:
        self._map = (self._snapshot()[0], starts)

    def _query(self, handle):
        address = 0
        mbi = _MBI()
        size = ctypes.sizeof(mbi)
        self._k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_MBI), ctypes.c_size_t]
        self._k32.VirtualQueryEx.restype = ctypes.c_size_t
        while self._k32.VirtualQueryEx(handle, ctypes.c_void_p(address), ctypes.byref(mbi), size):
            base = mbi.BaseAddress or 0
            yield base, mbi.AllocationBase or 0, mbi.RegionSize, mbi.State, mbi.Protect, mbi.Type
            address = base + mbi.RegionSize

    def _attach(self, pid: int | None, index: int | None = None) -> None:
        pids = [pid] if pid is not None else _ordered_mumu_vm_pids()
        if not pids:
            raise RuntimeError('MuMu Player is not running. Start MuMu Player and open Clash Royale first.')
        if pid is None:
            pids = vm_pids_for_instance(index, pids)
        self._k32.OpenProcess.restype = wintypes.HANDLE
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                                ctypes.POINTER(ctypes.c_size_t)]
        failures = []
        for candidate in pids:
            handle = self._k32.OpenProcess(READ_ONLY_ACCESS, False, candidate)
            if not handle:
                failures.append(f'PID {candidate}: open failed ({ctypes.get_last_error()})')
                continue
            raw_regions = list(self._query(handle))
            blocks = guest_ram_blocks(raw_regions)
            if not blocks:
                self._k32.CloseHandle(handle)
                failures.append(f'PID {candidate}: no guest RAM block')
                continue
            self._handle, self.host_pid = handle, candidate
            fallback_candidate = None
            for layout_idx, (layout, block_starts) in enumerate(_candidate_layouts_with_starts(blocks)):
                if any(layout[k - 1][1] > layout[k][0] for k in range(1, len(layout))):
                    continue
                self._map = (layout, [region[0] for region in layout])
                try:
                    discovery = discover_process_cr3s(self)
                    sig, cr3s = discovery
                    if layout_is_plausible(sig):
                        self._block_starts = block_starts
                        tracked = {alloc for alloc, _ in block_starts}
                        self._fully_committed = bool(tracked) and all(
                            state == MEM_COMMIT and kind == MEM_PRIVATE and (protect & WRITABLE)
                            for _, alloc, _, state, protect, kind in raw_regions
                            if alloc in tracked
                        )
                        self._attach_discovery = (tuple(self.regions()), discovery)
                        return
                    failures.append(
                        f'PID {candidate} layout#{layout_idx}: implausible '
                        f'(pml4_count={sig.pml4_count}, check_val=0x{sig.check_val:x}, cr3s={len(cr3s)})'
                    )
                    if sig.pml4_count >= 4 and len(cr3s) >= 4 and sig.check_val not in (0, 0xFFFFFFFFFFFFFFFF):
                        if fallback_candidate is None or sig.pml4_count > fallback_candidate[0]:
                            fallback_candidate = (sig.pml4_count, layout, block_starts, discovery)
                except Exception as error:
                    failures.append(f'PID {candidate} layout#{layout_idx}: {error}')
            if fallback_candidate is not None:
                _, layout, block_starts, discovery = fallback_candidate
                self._map = (layout, [region[0] for region in layout])
                self._block_starts = block_starts
                tracked = {alloc for alloc, _ in block_starts}
                self._fully_committed = bool(tracked) and all(
                    state == MEM_COMMIT and kind == MEM_PRIVATE and (protect & WRITABLE)
                    for _, alloc, _, state, protect, kind in raw_regions
                    if alloc in tracked
                )
                self._attach_discovery = (tuple(self.regions()), discovery)
                return
            self._k32.CloseHandle(handle)
            self._handle = None
        if any('no guest RAM block' in f for f in failures):
            raise RuntimeError(
                'Could not read MuMu guest RAM — ' + '; '.join(failures) + '. '
                'Enable Windows Virtual Machine Platform (Win+R -> optionalfeatures -> check Virtual Machine Platform -> restart PC) '
                'or use rooted ADB observers.'
            )
        raise RuntimeError('Could not read MuMu guest RAM. Open Clash Royale in MuMu Player first. ' + '; '.join(failures))

    def regions(self) -> list[tuple[int, int, int]]:
        return list(self._snapshot()[0])

    def take_process_cr3s(self):
        """Consume only the accepted layout's attach results, never a persistent process cache."""
        cached = self.__dict__.pop('_attach_discovery', None)
        if cached is not None and cached[0] == tuple(self.regions()):
            return cached[1]
        return None

    def refresh_regions(self) -> None:
        """Re-query VirtualQueryEx for the attached guest RAM allocations so lazily committed pages become readable.

        Fail closed (invalidate map) if any tracked backing allocation disappeared or produced an overlapping GPA map.
        """
        if not self._handle or not self._block_starts:
            return
        start_by_base = dict(self._block_starts)
        seen_allocations: set[int] = set()
        has_uncommitted = False
        regions: list[tuple[int, int, int]] = []
        for base, allocation, size, state, protect, kind in self._query(self._handle):
            if allocation in start_by_base:
                if state == MEM_COMMIT and kind == MEM_PRIVATE and (protect & WRITABLE):
                    seen_allocations.add(allocation)
                    gpa = start_by_base[allocation] + (base - allocation)
                    regions.append((gpa, gpa + size, base))
                else:
                    has_uncommitted = True
        if not regions or seen_allocations != set(start_by_base):
            self._map = ([], [])
            self._fully_committed = False
            return
        regions.sort()
        if any(regions[k - 1][1] > regions[k][0] for k in range(1, len(regions))):
            self._map = ([], [])
            self._fully_committed = False
            return
        self._map = (regions, [region[0] for region in regions])
        self._fully_committed = not has_uncommitted

    def _refresh_on_miss(self) -> bool:
        if not self._handle or not self._block_starts:
            return False
        now = time.monotonic()
        if now - self._last_refresh < 0.25:
            return False
        self._last_refresh = now
        self.refresh_regions()
        return True

    def read_gpa(self, gpa: int, size: int) -> bytes | None:
        if not self._handle or size <= 0 or gpa < 0:
            return None
        for attempt in (0, 1):
            host = self._host(gpa, size)
            if host is not None:
                # Bound retained storage; large reads use a temporary allocation. Each thread owns
                # its scratch space, and the returned bytes never alias that space.
                scratch = getattr(self, '_read_buffers', None)
                if scratch is None:
                    scratch = self._read_buffers = threading.local()
                if size <= 65536:
                    if not hasattr(scratch, 'buffer'):
                        scratch.buffer = ctypes.create_string_buffer(65536)
                        scratch.got = ctypes.c_size_t()
                        scratch.got_ref = ctypes.byref(scratch.got)
                    buffer, got, got_ref = scratch.buffer, scratch.got, scratch.got_ref
                else:
                    buffer, got = ctypes.create_string_buffer(size), ctypes.c_size_t()
                    got_ref = ctypes.byref(got)
                got.value = 0
                if self._k32.ReadProcessMemory(self._handle, ctypes.c_void_p(host), buffer, size, got_ref) and got.value == size:
                    return ctypes.string_at(buffer, size)
            if attempt == 1 or not self._refresh_on_miss():
                return None
        return None

    def _host(self, gpa: int, size: int) -> int | None:
        regions, starts = self._snapshot()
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
        index = bisect.bisect_right(starts, gpa) - 1
        if index < 0:
            return None
        start, end, host = regions[index]
        return host + (gpa - start) if gpa + size <= end else None

    def read_gpa_into(self, gpa: int, dest_ptr: int, size: int) -> int:
        """Straight into the caller's buffer: the page scans make thousands of reads, so no buffer is built per read."""
        handle = self._handle
        if not handle or size <= 0 or gpa < 0:
            return 0
        host = self._host(gpa, size)
        if host is None:
            return 0
        if not self._rpm(handle, host, dest_ptr, size, self._got_ref):
            return 0
        return int(self._got.value)

    def read_gpas_into(self, gpas, dest_ptr: int) -> bool:
        """Batch-read 4 KiB pages into a contiguous buffer, coalescing contiguous spans with minimal Python overhead."""
        handle = self._handle
        if not handle:
            return False
        n = len(gpas)
        if n == 0:
            return True
        regions, starts = self._snapshot()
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
                host = r0_h + (start_gpa - r0_s)
            elif has_r1 and r1_s <= start_gpa and end_gpa <= r1_e:
                host = r1_h + (start_gpa - r1_s)
            elif n_reg > 2:
                idx = bisect.bisect_right(starts, start_gpa) - 1
                if idx < 0:
                    return False
                rs, re_, rh = regions[idx]
                if end_gpa > re_:
                    return False
                host = rh + (start_gpa - rs)
            else:
                return False
            if not rpm(handle, host, dest_ptr + (i << 12), span, got_ref) or got.value != span:
                return False
            i = j
        return True

    def close(self) -> None:
        self.__dict__.pop('_attach_discovery', None)
        self._fully_committed = False
        if self._handle:
            self._k32.CloseHandle(self._handle)
            self._handle = None


def mumu_host_ram(observer_mode: str) -> bool:
    """MuMu runs through host RAM (no root, no ADB for memory) whenever its VM is up and memory is observed."""
    return observer_mode in ('memory', 'vision_shadow') and mumu_vm_running()


def mumu_vm_running() -> bool:
    """True when MuMu's VM process exists (cheap: no memory is opened)."""
    if os.name != 'nt':
        return False
    try:
        return bool(_ordered_mumu_vm_entries())
    except OSError:
        return False


def _fallback_cache_path():
    from .install_config import ROOT
    return ROOT / 'runtime' / 'mumu-ram-fallback.json'


def current_mumu_vm_pid(index: int | None = None) -> int | None:
    if os.name != 'nt':
        return None
    try:
        pids = _ordered_mumu_vm_pids()
        if not pids:
            return None
        matched = vm_pids_for_instance(index, pids)
        return int(matched[0]) if matched else None
    except Exception:
        return None


def mumu_host_ram_cached_fallback(index: int | None = None) -> str | None:
    """Return cached fallback reason if this exact running MuMu VM PID already fell back to rooted ADB."""
    import json
    import time as _time
    pid = current_mumu_vm_pid(index)
    if pid is None:
        return None
    path = _fallback_cache_path()
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
        if int(data.get('pid') or 0) != pid:
            return None
        if (_time.time() - float(data.get('at') or 0)) > 12 * 3600:
            return None
        return str(data.get('reason') or 'MuMu host RAM unavailable for this VM layout')
    except Exception:
        return None


_HOST_RAM_PROBE_CACHE: dict[int, tuple[bool, float]] = {}
_HOST_RAM_PROBE_LOCK = threading.Lock()
_HOST_RAM_PROBE_OK_TTL = 300.0
_HOST_RAM_PROBE_FAIL_TTL = 30.0


def probe_mumu_host_ram(index: int | None = None) -> bool:
    """Prove host RAM actually works for this running MuMu instance by attaching read-only once per VM PID."""
    if os.name != 'nt':
        return False
    pid = current_mumu_vm_pid(index)
    if pid is None:
        return False
    if mumu_host_ram_cached_fallback(index) is not None:
        with _HOST_RAM_PROBE_LOCK:
            _HOST_RAM_PROBE_CACHE.pop(pid, None)
        return False
    now = time.monotonic()
    with _HOST_RAM_PROBE_LOCK:
        cached = _HOST_RAM_PROBE_CACHE.get(pid)
        if cached is not None:
            ok, at = cached
            if (now - at) < (_HOST_RAM_PROBE_OK_TTL if ok else _HOST_RAM_PROBE_FAIL_TTL):
                return ok
    ok = False
    phys = None
    try:
        phys = MuMuPhysicalMemory(pid=pid, index=index)
        ok = True
    except Exception:
        ok = False
    finally:
        if phys is not None:
            try:
                phys.close()
            except Exception:
                pass
    with _HOST_RAM_PROBE_LOCK:
        _HOST_RAM_PROBE_CACHE[pid] = (ok, time.monotonic())
    return ok


def note_mumu_host_ram_fallback(index: int | None, reason: str, pid: int | None = None) -> None:
    import time as _time
    from .autoplay import atomic_json
    target_pid = pid if (type(pid) is int and pid > 0) else current_mumu_vm_pid(index)
    if type(target_pid) is not int or target_pid <= 0:
        return
    with _HOST_RAM_PROBE_LOCK:
        _HOST_RAM_PROBE_CACHE.pop(int(target_pid), None)
    path = _fallback_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, dict(pid=int(target_pid), index=index, reason=str(reason), at=_time.time()))
    except Exception:
        pass


def clear_mumu_host_ram_fallback() -> None:
    with _HOST_RAM_PROBE_LOCK:
        _HOST_RAM_PROBE_CACHE.clear()
    try:
        path = _fallback_cache_path()
        if path.exists():
            path.unlink()
    except OSError:
        pass
