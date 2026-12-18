"""Automate de session hors-combat (adapte de ZilchAI `autoplay.py`).

Gere les modes de session (`off`, `games`, `wins`, `nonstop`), le budget de reprises en gemmes,
et la recuperation d'ecrans/popups via `UiProbe`.
"""
from __future__ import annotations

import threading
import time
from typing import Any

MODES = ("off", "games", "wins", "nonstop")


class AutoPlayState:
    """Machine a etats legere pour piloter une serie de parties (games / wins / nonstop)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.mode: str = "off"
        self.target: int = 0
        self.games: int = 0
        self.wins: int = 0
        self.losses: int = 0
        self.gem_restart: bool = False
        self.gem_limit: int = 0
        self.gems_spent: int = 0
        self.started_at: float = 0.0

    def configure(
        self,
        mode: str,
        target: int = 0,
        *,
        gem_restart: bool = False,
        gem_limit: int = 0,
        gems_spent: int = 0,
    ) -> str:
        if mode not in MODES:
            return f"unknown mode {mode}"
        with self.lock:
            self.mode = mode
            self.target = max(0, int(target))
            self.gem_restart = bool(gem_restart)
            self.gem_limit = max(0, int(gem_limit))
            self.gems_spent = max(0, int(gems_spent))
            self.games = self.wins = self.losses = 0
            self.started_at = time.time()
        return "ok"

    def on_match_end(self, won: bool | None) -> bool:
        """Enregistre une fin de partie. Retourne True si la session peut continuer."""
        with self.lock:
            if self.mode == "off":
                return False
            self.games += 1
            if won is True:
                self.wins += 1
            elif won is False:
                self.losses += 1
            if self.done():
                self.mode = "off"
                return False
            return True

    def can_spend_gems(self, cost: int = 100) -> bool:
        with self.lock:
            return self.gem_restart and (self.gem_limit == 0 or self.gems_spent + cost <= self.gem_limit)

    def record_gem_spend(self, cost: int = 100) -> None:
        with self.lock:
            self.gems_spent += int(cost)

    def done(self) -> bool:
        if self.mode == "games":
            return self.target > 0 and self.games >= self.target
        if self.mode == "wins":
            return self.target > 0 and self.wins >= self.target
        return False

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {
                "mode": self.mode,
                "target": self.target,
                "games": self.games,
                "wins": self.wins,
                "losses": self.losses,
                "gems_spent": self.gems_spent,
                "done": self.done(),
            }
