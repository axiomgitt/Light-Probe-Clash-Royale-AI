"""Detection des animations de coffres Lucky Drop / recompenses.

Fonctionne directement sur les octets RGBA bruts de `MatchAutomator._screen()` quelle que soit
la resolution MuMu (900x2000, 1080x1920, etc.) sans ecrire de fichier temporaire.
"""
from __future__ import annotations

import numpy as np

SAMPLE_W, SAMPLE_H = 135, 240
STAR_LAYOUTS = (
    ((67, 63),),
    ((59, 63), (76, 63)),
    ((51, 63), (67, 63), (84, 63)),
    ((67, 54), (51, 63), (84, 63), (67, 72)),
    ((59, 55), (76, 55), (52, 68), (68, 68), (84, 68)),
)


def _downsample_rgba(w: int, h: int, rgba: bytes | memoryview) -> np.ndarray | None:
    try:
        arr = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4).reshape((h, w, 4))[:, :, :3]
        ys = np.linspace(0, h - 1, SAMPLE_H).astype(np.int32)
        xs = np.linspace(0, w - 1, SAMPLE_W).astype(np.int32)
        return arr[np.ix_(ys, xs)].astype(np.int16)
    except Exception:
        return None


def _sides_are_plain(pixels: np.ndarray) -> bool:
    for side in (pixels[9:140, 3:25], pixels[9:140, 110:132]):
        if any((np.abs(np.diff(side, axis=axis)).max(axis=2) > 25).mean() > 0.065 for axis in (0, 1)):
            return False
    return True


def detect_lucky_chest(w: int, h: int, rgba: bytes | memoryview) -> str | None:
    """Retourne `'chest'`, `'reward'`, `'card'`, `'purple_backdrop'` ou `None`."""
    pixels = _downsample_rgba(w, h, rgba)
    if pixels is None or not _sides_are_plain(pixels):
        return None
    red, green, blue = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
    stars = (red > 219) & (green > 196) & (blue > 108) & (red - blue >= 30) & (green - blue >= 24)
    # "card": the card won, shown with its stars near the top once the chest is open
    for scene, offset in (("chest", 0), ("reward", -21), ("card", -40)):
        for layout in STAR_LAYOUTS:
            if all(
                0 <= y + offset - 6 and y + offset + 7 <= SAMPLE_H
                and stars[y + offset - 6 : y + offset + 7, x - 6 : x + 7].mean() >= 0.25
                for x, y in layout
            ):
                return scene
    # Fond violet uni d'un coffre / recompense sans etoiles
    r2, g2, b2 = red[9:230], green[9:230], blue[9:230]
    if ((b2 > r2 + 10) & (r2 > g2 + 20)).mean() > 0.50:
        return "purple_backdrop"
    return None
