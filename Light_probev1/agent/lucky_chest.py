"""Detection des animations de coffres Lucky Drop / recompenses, and of the rewards of a challenge (collect_page).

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


# ------------------------------------------------------------------ rewards of a challenge
# "Unclaimed rewards", opened by the game when a challenge that is over is started again: one page for each reward, with
# a yellow Next button that has to be tapped itself. Measured on the real page (grand challenge, 2026-12-30).
def _blocks(w: int, h: int, rgba: bytes | memoryview) -> np.ndarray:
    a = np.frombuffer(rgba, dtype=np.uint8, count=w * h * 4).reshape((h, w, 4))[:, :, :3]
    s = max(1, w // 225)
    return a[::s, ::s].astype(np.int16)


def next_button(w: int, h: int, rgba: bytes | memoryview) -> tuple[int, int] | None:
    """The middle of the only yellow button at the bottom of a plain blue page without the menu of the game, or None."""
    a = _blocks(w, h, rgba)
    rows, cols = a.shape[:2]
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    foot, sides = slice(int(0.93 * rows), int(0.99 * rows)), slice(int(0.72 * rows), int(0.92 * rows))
    blue = (b > r + 40) & (b > g + 15)
    if blue[foot].mean() < 0.95 or blue[sides, : cols // 8].mean() < 0.95 or blue[sides, -(cols // 8):].mean() < 0.95:
        return None
    top = int(0.70 * rows)
    yellow = ((r >= 225) & (g >= 140) & (g <= 215) & (b <= 100))[top:int(0.92 * rows)]
    ys, xs = np.nonzero(yellow)
    if len(xs) < 50:
        return None
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    wide, high = (x1 - x0) / cols, (y1 - y0) / rows
    if not (0.18 <= wide <= 0.60 and 0.030 <= high <= 0.10 and abs((x0 + x1) / 2 / cols - 0.5) <= 0.03
            and len(xs) >= 0.5 * (x1 - x0) * (y1 - y0)):
        return None
    return round((x0 + x1) / 2 * w / cols), round((top + (y0 + y1) / 2) * h / rows)


def collect_page(w: int, h: int, rgba: bytes | memoryview) -> tuple[int, int] | None:
    """The Next button of a page of unclaimed rewards, known by the dark blue banner between two gold bands at its
    top: no text is read, the page is the same in every language. None: another page."""
    a = _blocks(w, h, rgba)
    rows, cols = a.shape[:2]
    part = a[int(0.17 * rows):int(0.28 * rows)]
    r, g, b = part[..., 0], part[..., 1], part[..., 2]
    cloth = (r < 60) & (b > 70) & (g < 100) & (b * 10 > g * 17)
    gold = (r > 190) & (g > 120) & (g < 225) & (b < 110)
    if cloth[:, int(0.30 * cols):int(0.70 * cols)].mean() < 0.20:         # 0.33 with three lines of text on it
        return None
    if min(gold[:, int(0.14 * cols):int(0.30 * cols)].mean(), gold[:, int(0.70 * cols):int(0.86 * cols)].mean()) < 0.12:
        return None
    return next_button(w, h, rgba)
