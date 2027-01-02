"""Sonde UI & popups hors-combat.

Utilise `outils/light_tools/popup_probe_x86_64` (lecture seule) et `uiautomator` en fallback
pour detecter :
- l'ecran d'accueil propre (`clear_home`),
- les popups bloquants (`CONFIRM_POPUP`, coffres, recompenses),
- la boite Android native `RETRY LOGIN` apres perte de connexion.
"""
from __future__ import annotations

import html
import json
import re
import time
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

SONDE = Path(__file__).resolve().parent.parent
POPUP_BIN = SONDE / "outils" / "light_tools" / "popup_probe_x86_64"
POPUP_REMOTE = "/data/local/tmp/light_popup_probe"
# What the game writes on its connection windows, in each of its languages.
TEXTS_FILE = Path(__file__).resolve().parent / "connection_texts.json"


def _plain(text: str) -> str:
    """The same text whatever its capitals and accents: Android writes the buttons in capitals."""
    text = unicodedata.normalize("NFKD", html.unescape(text).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("\u0131", "i")
    return " ".join(text.split())


def _texts() -> dict[str, frozenset]:
    if not _texts.known:
        try:
            _texts.known = {k: frozenset(_plain(t) for t in v)
                            for k, v in json.loads(TEXTS_FILE.read_text("utf-8")).items()}
        except (OSError, ValueError):
            _texts.known = {"login": frozenset(map(_plain, ("Retry login", "Try again", "Reconnexion", "Réessayer")))}
    return _texts.known


_texts.known = {}


class UiProbe:
    """Inspecteur d'ecran leger pour securiser `MatchAutomator` hors combat."""

    def __init__(self, adb: str, serial: str, *, package: str = "com.supercell.clashroyale", connect: bool = False) -> None:
        self.adb = str(adb)
        self.serial = str(serial)
        self.package = package
        self._pushed = False
        self._connect = connect          # Rootless mode: nothing else keeps ADB connected to the emulator
        self.dump_failed = False         # the last look could not read the screen at all
        self._size: tuple[int, int] | None = None
        self._turned = False
        self._connect_at = -1e9
        self._flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _sh(self, cmd: str, timeout: float = 8.0) -> str:
        try:
            r = subprocess.run(
                [self.adb, "-s", self.serial, "shell", cmd],
                capture_output=True, text=True, timeout=timeout, creationflags=self._flags,
            )
            return r.stdout or ""
        except Exception:
            return ""

    def _ensure_pushed(self) -> bool:
        if self._pushed:
            return True
        if not POPUP_BIN.is_file():
            return False
        if "ok" not in self._sh(f"[ -x {POPUP_REMOTE} ] && echo ok"):
            try:
                subprocess.run(
                    [self.adb, "-s", self.serial, "push", str(POPUP_BIN), POPUP_REMOTE],
                    capture_output=True, timeout=15, creationflags=self._flags,
                )
                self._sh(f"chmod 755 {POPUP_REMOTE}")
            except Exception:
                return False
        self._pushed = True
        return True

    def popups(self) -> dict[str, Any]:
        """Lit l'etat UI (`state`, `popups`, `layers`) via `popup_probe_x86_64`."""
        if not self._ensure_pushed():
            return {}
        pid = self._sh(f"pidof {self.package}").strip().split()
        if not pid:
            return {}
        out = self._sh(f"su 0 {POPUP_REMOTE} {pid[0]}")
        start = out.find("{")
        if start < 0:
            return {}
        try:
            return json.loads(out[start:])
        except ValueError:
            return {}

    def is_clear_home(self) -> bool:
        p = self.popups()
        return p.get("state") == 3 and not p.get("popups")

    UI_DUMP = "/data/local/tmp/light_ui.xml"

    def screen_size(self) -> tuple[int, int] | None:
        """The screen in the pixels of connection_window, as it is turned now. None when it cannot be read."""
        if self._size is None:
            found = re.findall(r"(\d+)x(\d+)", self._sh("wm size", timeout=5.0))
            if found:
                self._size = (int(found[-1][0]), int(found[-1][1]))      # a size set by hand comes last
        if self._size is None:
            return None
        return self._size[::-1] if self._turned else self._size

    def connection_window(self) -> tuple[str, tuple[int, int]] | None:
        """The window the game opens when it loses its server, in any of its languages: what it is and its button.
        "lost": the button logs in again. "maintenance": the servers are down. "other_device": the account was opened
        elsewhere. None: no such window."""
        # Through a file: without a terminal, /dev/tty gives nothing back.
        command = (f"rm -f {self.UI_DUMP}; uiautomator dump {self.UI_DUMP} >/dev/null 2>&1; "
                   f"cat {self.UI_DUMP}; rm -f {self.UI_DUMP}")
        started = time.monotonic()
        xml = self._sh(command, timeout=8.0)
        # A quick failure is a device that is not connected; a slow one is a busy emulator, which connecting does not
        # help. At most once a minute: with ADB off in MuMu, every look would start three programs for nothing.
        if "<hierarchy" not in xml and self._connect and ":" in self.serial \
                and time.monotonic() - started < 3.0 and time.monotonic() - self._connect_at >= 60.0:
            self._connect_at = time.monotonic()
            try:
                subprocess.run([self.adb, "connect", self.serial], capture_output=True, timeout=6, creationflags=self._flags)
            except Exception:
                pass
            xml = self._sh(command, timeout=8.0)
        self.dump_failed = "<hierarchy" not in xml
        turn = re.search(r'<hierarchy[^>]*\brotation="(\d)"', xml)
        self._turned = bool(turn and int(turn.group(1)) % 2)
        # Not the windows of Android or of the emulator: their "Retry" is not the game's.
        nodes = [(_plain(m.group(1)), tuple(map(int, m.groups()[2:]))) for m in re.finditer(
            r'text="([^"]*)"([^>]*)bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml)
            if not re.search(r'\bpackage="(android|com\.android\.|com\.google\.|com\.mumu\.|com\.netease\.)', m.group(2))]
        known, seen = _texts(), {text for text, _box in nodes}

        def says(kind: str) -> bool:
            """One of these sentences is on the window, alone or inside a longer text."""
            wanted = known.get(kind, frozenset())
            # a short Latin word could sit in any sentence; Chinese, Japanese and Korean say it in a few characters
            long_enough = lambda w: len(w) >= (12 if re.search(r"[a-z]", w) else 5)  # noqa: E731
            return bool(seen & wanted) or any(long_enough(w) and w in text for w in wanted for text in seen)
        for text, (x0, y0, x1, y1) in nodes:
            if text and (text in known.get("login", ()) or text in known.get("reload", ())):
                kind = "other_device" if says("other_device") else "maintenance" if says("maintenance") else "lost"
                if not says("unlock"):
                    return kind, ((x0 + x1) // 2, (y0 + y1) // 2)
        return None

    def find_retry_login_button(self) -> tuple[int, int] | None:
        """The button that logs in again, None when there is none or when the account is used elsewhere."""
        found = self.connection_window()
        return found[1] if found is not None and found[0] != "other_device" else None
