"""Degats exacts des sorts sur les tours (adapte de ZilchAI `tower_spells.py`, build 16.635.8 + S90).

Permet de verifier si Flèches (`Arrows`) ou Boule de Neige (`Snowball`) termine une tour
ennemie selon son niveau exact et si la case cible touche bien la tour.
"""
from __future__ import annotations

from dataclasses import dataclass

# Degats exacts sur tour par niveau (1..16) pour le build 16.635.8 + patchs S90
CROWN_DAMAGE: dict[str, tuple[int, ...]] = {
    "Arrows": (0, 30, 33, 36, 39, 42, 48, 51, 57, 63, 69, 75, 81, 90, 99, 108, 120),
    "Snowball": (0, 18, 20, 21, 24, 26, 28, 31, 34, 37, 41, 45, 49, 54, 60, 65, 72),
}
CARD_ID_TO_SPELL: dict[int, str] = {
    28000001: "Arrows",
    28000017: "Snowball",
}
RADIUS_GU: dict[str, float] = {"Arrows": 3500.0, "Snowball": 2500.0}

# Coordonnees monde des tours adverses vues par owner=0 (et miroitees pour owner=1)
TOWERS_OWNER0: dict[str, tuple[float, float, float]] = {
    "left": (3500.0, 25500.0, 1000.0),
    "right": (14500.0, 25500.0, 1000.0),
    "king": (9000.0, 29000.0, 1400.0),
}
TOWERS_OWNER1: dict[str, tuple[float, float, float]] = {
    "left": (3500.0, 6500.0, 1000.0),
    "right": (14500.0, 6500.0, 1000.0),
    "king": (9000.0, 3000.0, 1400.0),
}


def crown_damage(card_id: int, level: int) -> int:
    name = CARD_ID_TO_SPELL.get(int(card_id))
    if not name:
        return 0
    table = CROWN_DAMAGE[name]
    idx = max(0, min(len(table) - 1, int(level)))
    return table[idx]


def hits_tower(x: float, y: float, radius: float, tower_pos: tuple[float, float, float]) -> bool:
    tx, ty, half_w = tower_pos
    dx = max(abs(x - tx) - half_w, 0.0)
    dy = max(abs(y - ty) - half_w, 0.0)
    return dx * dx + dy * dy < radius * radius


@dataclass(frozen=True)
class FinishCheck:
    spell: str
    tower: str
    damage: int
    tower_hp: int
    target_hits: bool
    suggested_col: int
    suggested_row: int


def check_tower_finish(
    card_id: int,
    level: int,
    owner: int,
    col: int,
    row: int,
    enemy_towers: dict[str, int],
) -> FinishCheck | None:
    """Verifie si `card_id` (Arrows/Snowball) finit une tour adverse (`enemy_towers = {'left': hp, ...}`)."""
    name = CARD_ID_TO_SPELL.get(int(card_id))
    if not name:
        return None
    dmg = crown_damage(card_id, level)
    if dmg <= 0:
        return None
    radius = RADIUS_GU[name]
    towers = TOWERS_OWNER0 if owner == 0 else TOWERS_OWNER1
    wx, wy = col * 1000.0 + 500.0, row * 1000.0 + 500.0
    for tname in ("left", "right", "king"):
        hp = int(enemy_towers.get(tname) or 0)
        if 0 < hp <= dmg:
            tpos = towers[tname]
            return FinishCheck(
                spell=name,
                tower=tname,
                damage=dmg,
                tower_hp=hp,
                target_hits=hits_tower(wx, wy, radius, tpos),
                suggested_col=int(tpos[0] // 1000),
                suggested_row=int(tpos[1] // 1000),
            )
    return None
