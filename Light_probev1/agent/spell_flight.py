"""Temps de vol exacts des sorts et voyageurs (issu de ZilchAI `il/flight.py`).

Permet d'estimer le tick d'impact d'un sort ou d'une troupe tunnel/aerienne (Mineur, Foreuse,
Boule de Feu, Fleches, Roquette, Fut a Gobelins, Buche, etc.) en fonction de la distance
depuis la Tour du Roi du lanceur.
"""
from __future__ import annotations

import math

KING_TOWER: dict[int, tuple[int, int]] = {0: (9000, 3000), 1: (9000, 29000)}
UNIT_APPEARS_AFTER = 1

# (base_ticks, ticks_par_case) calibres sur le moteur natif
FLIGHT: dict[int, tuple[float, float]] = {
    28000000: (-0.48, 1.681),   # Fireball
    28000001: (-2.34, 0.975),   # Arrows
    28000003: (-0.77, 2.881),   # Rocket
    28000004: (-0.97, 2.515),   # GoblinBarrel
    28000017: (-1.01, 1.268),   # Snowball
    28000011: (8.0, 0.0),       # Log
    28000015: (8.0, 0.0),       # BarbLog
    26000032: (-4.19, 1.706),   # Miner
    27000013: (-10.9, 4.04),    # GoblinDrill
    28000005: (0.0, 0.0),       # Freeze
    28000007: (0.0, 0.0),       # Lightning
    28000008: (0.0, 0.0),       # Zap
    28000009: (0.0, 0.0),       # Poison
    28000010: (0.0, 0.0),       # Graveyard
    28000012: (0.0, 0.0),       # Tornado
    28000014: (0.0, 0.0),       # Earthquake
    28000023: (0.0, 0.0),       # DarkMagic
    28000024: (0.0, 0.0),       # GoblinCurse
    28000026: (0.0, 0.0),       # Vines
}

TRAVELLERS: dict[int, str] = {
    28000000: "Fireball",
    28000001: "Arrows",
    28000003: "Rocket",
    28000004: "GoblinBarrel",
    28000005: "Freeze",
    28000007: "Lightning",
    28000008: "Zap",
    28000009: "Poison",
    28000010: "Graveyard",
    28000011: "Log",
    28000012: "Tornado",
    28000014: "Earthquake",
    28000015: "BarbLog",
    28000017: "Snowball",
    28000018: "RoyalDelivery",
    28000023: "DarkMagic",
    28000024: "GoblinCurse",
    28000026: "Vines",
    26000032: "Miner",
    27000013: "GoblinDrill",
}


def distance_tiles(owner: int, tile: tuple[float, float]) -> float:
    """Distance en cases entre la Tour du Roi de `owner` et la case `(col, row)`."""
    kx, ky = KING_TOWER[int(owner)]
    return math.hypot(tile[0] * 1000.0 + 500.0 - kx, tile[1] * 1000.0 + 500.0 - ky) / 1000.0


def flight_ticks(card_id: int, owner: int, tile: tuple[float, float] | None) -> int:
    """Nombre de ticks (50 ms/tick) entre le lancement et l'impact/apparition sur `tile`."""
    fit = FLIGHT.get(int(card_id))
    if fit is None or tile is None:
        return UNIT_APPEARS_AFTER
    base, per_tile = fit
    return max(0, round(base + per_tile * distance_tiles(owner, tile)))


def expected_impact_tick(
    card_id: int,
    owner: int,
    tile: tuple[float, float] | None,
    execute_tick: int,
) -> int:
    return int(execute_tick) + flight_ticks(card_id, owner, tile)
