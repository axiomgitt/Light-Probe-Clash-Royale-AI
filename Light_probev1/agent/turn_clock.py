"""Horloge d'arrivee des ticks serveur (issu de ZilchAI `turn_clock.py`).

Suit l'arrivee des paquets serveur via `outils/light_tools/turn_clock_x86_64` sur MuMu et
calcule le timestamp `at_us` optimal pour `fast_tap` (`at <us> stroke ...`) afin d'eliminer
les 3 a 8 ticks de derive entre la decision et l'atterrissage de la carte.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

import build_profiles

SONDE = Path(__file__).resolve().parent.parent
TURN_CLOCK_BIN = SONDE / "outils" / "light_tools" / "turn_clock_x86_64"
TURN_CLOCK_REMOTE = "/data/local/tmp/light_turn_clock"

AIM_MS = 370
TOUCH_TO_UP_US = 44_500
CERTAIN_MIN_TICKS = 22
CERTAIN_DIGIT = 2


def certain_land(moment: int) -> int:
    """Prochain tick d'atterrissage garanti a partir du tick courant."""
    land = int(moment) + CERTAIN_MIN_TICKS
    return land + (CERTAIN_DIGIT - land) % 10


class TurnClock:
    """Thread de suivi `turn_clock` en lecture seule sur l'emulateur MuMu."""

    def __init__(
        self,
        adb: str,
        serial: str,
        *,
        version_code: int = 160635013,
        abi: str = "x86_64",
        autostart: bool = True,
    ) -> None:
        self.adb = str(adb)
        self.serial = str(serial)
        self.version_code = int(version_code)
        self.abi = abi
        self.lock = threading.Lock()
        self.arrivals: deque[tuple[int, int]] = deque(maxlen=200)
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if autostart and TURN_CLOCK_BIN.is_file():
            threading.Thread(target=self._run, daemon=True, name="light-turn-clock").start()

    def _adb(self, *args: str, timeout: float = 10.0) -> str:
        r = subprocess.run(
            [self.adb, "-s", self.serial, *args],
            capture_output=True, text=True, timeout=timeout, creationflags=self._flags,
        )
        return (r.stdout or "").strip()

    def _ensure_pushed(self) -> bool:
        if not TURN_CLOCK_BIN.is_file():
            return False
        if "ok" not in self._adb("shell", f"[ -x {TURN_CLOCK_REMOTE} ] && echo ok"):
            self._adb("push", str(TURN_CLOCK_BIN), TURN_CLOCK_REMOTE, timeout=20.0)
            self._adb("shell", f"chmod 755 {TURN_CLOCK_REMOTE}")
        return True

    def _run(self) -> None:
        profile = build_profiles.get_profile(self.version_code, self.abi)
        if not profile:
            return
        manager_rva = int(profile["manager_rva"])
        root_off = build_profiles.ROOT_CONTEXT_OFFSET
        while not self._stop.is_set():
            try:
                if not self._ensure_pushed():
                    return
                pid = self._adb("shell", "pidof com.supercell.clashroyale").split()
                if not pid:
                    time.sleep(2.0)
                    continue
                cmd = f"su 0 {TURN_CLOCK_REMOTE} {pid[0]} {hex(manager_rva)} {hex(root_off)} 1000 3600"
                proc = subprocess.Popen(
                    [self.adb, "-s", self.serial, "shell", cmd],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, bufsize=1, creationflags=self._flags,
                )
                self._proc = proc
                last = None
                assert proc.stdout is not None
                for line in proc.stdout:
                    if self._stop.is_set():
                        break
                    if not line.startswith("{"):
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    received = row.get("received")
                    if received is None:
                        continue
                    if last is not None and received != last:
                        with self.lock:
                            self.arrivals.append((int(row["us"]), int(received)))
                    last = received
            except Exception:
                pass
            time.sleep(2.0)

    def record_arrival(self, us: int, received_tick: int) -> None:
        with self.lock:
            self.arrivals.append((int(us), int(received_tick)))

    def arrival(self, received: int) -> int | None:
        with self.lock:
            return next((us for us, r in reversed(self.arrivals) if r == received), None)

    def newest(self) -> int | None:
        with self.lock:
            return self.arrivals[-1][1] if self.arrivals else None

    def touch_at(self, land: int, now_us: int, ready_us: int = 0) -> tuple[str, int | None]:
        """Calcule l'instant `at_us` pour que la pose atterrisse exactement au tick `land`."""
        received = int(land) - 13
        arrived = self.arrival(received)
        if arrived is None:
            newest = self.newest()
            return ("wait", None) if newest is None or newest < received else ("missed", None)
        start = arrived + AIM_MS * 1000 - TOUCH_TO_UP_US
        if start < max(int(now_us) + 5000, int(ready_us)):
            return ("missed", None)
        return ("tap", start)

    def close(self) -> None:
        self._stop.set()
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
