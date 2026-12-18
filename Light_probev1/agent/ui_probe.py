"""Sonde UI & popups hors-combat (adapte de ZilchAI `ui_nav.py` / `ui_catalog.py`).

Utilise `outils/light_tools/popup_probe_x86_64` (lecture seule) et `uiautomator` en fallback
pour detecter :
- l'ecran d'accueil propre (`clear_home`),
- les popups bloquants (`CONFIRM_POPUP`, coffres, recompenses),
- la boite Android native `RETRY LOGIN` apres perte de connexion.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

SONDE = Path(__file__).resolve().parent.parent
POPUP_BIN = SONDE / "outils" / "light_tools" / "popup_probe_x86_64"
POPUP_REMOTE = "/data/local/tmp/light_popup_probe"


class UiProbe:
    """Inspecteur d'ecran leger pour securiser `MatchAutomator` hors combat."""

    def __init__(self, adb: str, serial: str, *, package: str = "com.supercell.clashroyale") -> None:
        self.adb = str(adb)
        self.serial = str(serial)
        self.package = package
        self._pushed = False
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

    def find_retry_login_button(self) -> tuple[int, int] | None:
        """Cherche un bouton Android natif `RETRY LOGIN` via `uiautomator dump`."""
        xml = self._sh("uiautomator dump /dev/tty 2>/dev/null", timeout=6.0)
        for m in re.finditer(r'text="([^"]*)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml):
            text = m.group(1).strip().upper()
            if text in ("RETRY LOGIN", "REESSAYER", "RÉESSAYER"):
                x = (int(m.group(2)) + int(m.group(4))) // 2
                y = (int(m.group(3)) + int(m.group(5))) // 2
                return (x, y)
        return None
