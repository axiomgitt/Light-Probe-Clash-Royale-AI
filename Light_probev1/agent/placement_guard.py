"""Garde-fou de placement post-decision (adapte de ZilchAI `placement_guard.py`).

Corrige les quasi-rates geometriques connus juste avant le tap, sans toucher au modele IA :
- G-916 (Tour de l'Enfer vs Arc-X ennemi) : si le modele pose une Tour de l'Enfer dans la bande
  de quasi-rate (`7200 < d <= 8300 gu`) d'un Arc-X adverse, decale vers la case legale la plus
  proche a portee (`<= 7200 gu`) pour que la Tour de l'Enfer verrouille immediatement l'Arc-X.
"""
from __future__ import annotations

import math
from typing import Any

INFERNO_TOWER_CARD_IDS = frozenset({27000003, 13000099, 203000082})
XBOW_NAMES = frozenset({"xbow", "x-bow", "xbow_ev1", "xbow_hero"})
XBOW_CARD_IDS = frozenset({27000008})
INFERNO_XBOW_RANGE_GU = 7200.0
INFERNO_XBOW_NEAR_MISS_MAX_GU = 8300.0
COLS, ROWS = 18, 32


def _tile_center(col: int, row: int) -> tuple[float, float]:
    return (col * 1000.0 + 500.0, row * 1000.0 + 500.0)


def _live_enemy_xbows(raw: dict[str, Any] | None, owner: int) -> list[tuple[float, float]]:
    if not raw:
        return []
    out: list[tuple[float, float]] = []
    for obj in raw.get("objects") or ():
        if int(obj.get("owner", -1)) == owner:
            continue
        if int(obj.get("hp", 0) or 0) <= 0:
            continue
        name = str(obj.get("name") or "").strip().lower()
        cid = int(obj.get("cardId", -1) or -1)
        if name in XBOW_NAMES or cid in XBOW_CARD_IDS:
            out.append((float(obj.get("x", 0)), float(obj.get("y", 0))))
    return out


def guard_placement(
    card_id: int | None,
    col: int,
    row: int,
    owner: int,
    raw: dict[str, Any] | None,
    *,
    legal_tiles: set[tuple[int, int]] | None = None,
) -> tuple[int, int, str | None]:
    """Retourne `(col, row, note)` : inchange dans 99 % des cas, ajuste d'1 case sur quasi-rate connu."""
    if card_id is None or int(card_id) not in INFERNO_TOWER_CARD_IDS:
        return (col, row, None)
    xbows = _live_enemy_xbows(raw, owner)
    if not xbows:
        return (col, row, None)

    cx, cy = _tile_center(col, row)
    target_xbow = None
    best_d = 1e9
    for bx, by in xbows:
        d = math.hypot(cx - bx, cy - by)
        if d <= INFERNO_XBOW_RANGE_GU:
            return (col, row, None)  # deja a portee
        if INFERNO_XBOW_RANGE_GU < d <= INFERNO_XBOW_NEAR_MISS_MAX_GU and d < best_d:
            best_d = d
            target_xbow = (bx, by)
    if target_xbow is None:
        return (col, row, None)

    bx, by = target_xbow
    # Cherche la case legale la plus proche de (col, row) qui est <= 7200 gu de l'Arc-X
    best_tile: tuple[int, int] | None = None
    best_shift = 1e9
    min_r = 0 if owner == 0 else 17
    max_r = 14 if owner == 0 else 31
    for nc in range(max(0, col - 2), min(COLS, col + 3)):
        for nr in range(max(min_r, row - 2), min(max_r + 1, row + 3)):
            if legal_tiles is not None and (nc, nr) not in legal_tiles:
                continue
            tx, ty = _tile_center(nc, nr)
            if math.hypot(tx - bx, ty - by) <= INFERNO_XBOW_RANGE_GU:
                shift = math.hypot(nc - col, nr - row)
                if shift < best_shift:
                    best_shift = shift
                    best_tile = (nc, nr)

    if best_tile is None:
        return (col, row, None)
    return (best_tile[0], best_tile[1], f"G-916 Inferno->XBow ({col},{row})->{best_tile} (d={best_d:.0f}gu)")
