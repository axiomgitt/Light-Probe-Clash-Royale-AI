"""Humanisateur tactile local pour Light AI aligne sur les parametres ZilchAI (`tapper.py` v6).

Parametres alignes sur ZilchAI :
- double-tap exactement cale sur `PLAY_MS = 40 ms` (`card_hold 8..22` + `gap 4..16` + `tile_hold >= 6`),
  zero perte de reactivite par rapport au mode robot ;
- decalage gaussien borne : carte <= 42 %, case <= 35 % (reste garanti dans la case cible < 50 %),
  bouton <= 25 % ;
- courbe de pression en cloche (`0.08..0.95`), taille de contact (`major/minor`), angle (`-55..+55`),
  micro-derive du doigt (`<= 3.8 px`) ;
- drag courbe a 60 Hz (`16 ms` par pas), courbure laterale `bend <= 18 %`, tremblement `~2.5 px`,
  et `overshoot` naturel (30 % des drags depassent de 4..11 %, max 40 px, puis reviennent pile sur la case) ;
- `hover()` discret sur la main pendant les temps morts (35..140 ms).
"""
from __future__ import annotations

import math
import random

PLAY_MS = 40
DRAG_STEP_MS = 16.0


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else hi if val > hi else val


class HumanFinger:
    """Profil de doigt persistant sur une session (biais naturel, pression, taille, angle)."""

    STEP_MS = 6

    def __init__(self, width: int, height: int, seed: int | None = None) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.rng = random.Random(seed)
        k = self.width / 900.0
        self.base_major = self.rng.uniform(78.0, 132.0) * k
        self.base_ratio = self.rng.uniform(0.64, 0.86)
        self.base_pressure = self.rng.uniform(0.38, 0.72)
        self.card_bias = (self.rng.uniform(-0.09, 0.09), self.rng.uniform(-0.09, 0.09))
        self.tile_bias = (self.rng.uniform(-0.06, 0.06), self.rng.uniform(-0.06, 0.06))
        self.handedness = self.rng.choice((-1.0, 1.0))

    def _clamp_xy(self, x: float, y: float) -> tuple[int, int]:
        ix = int(round(_clamp(x, 0.0, self.width - 1.0)))
        iy = int(round(_clamp(y, 0.0, self.height - 1.0)))
        return ix, iy

    def _angle_for_x(self, x: float) -> int:
        norm = (x / self.width) * 2.0 - 1.0
        angle = norm * 22.0 + self.handedness * 9.0 + self.rng.gauss(0.0, 5.5)
        return int(round(_clamp(angle, -55.0, 55.0)))

    def card_point(self, center: tuple[float, float], card_size: tuple[float, float]) -> tuple[float, float]:
        fx = _clamp(self.card_bias[0] + self.rng.gauss(0.0, 0.16), -0.42, 0.42)
        fy = _clamp(self.card_bias[1] + self.rng.gauss(0.0, 0.16), -0.42, 0.42)
        return (center[0] + fx * card_size[0], center[1] + fy * card_size[1])

    def tile_point(self, center: tuple[float, float], tile_size: tuple[float, float]) -> tuple[float, float]:
        # Borne a 35 % de la case (ZilchAI: 37 %) -> reste garanti a l'interieur de la case cible
        fx = _clamp(self.tile_bias[0] + self.rng.gauss(0.0, 0.12), -0.35, 0.35)
        fy = _clamp(self.tile_bias[1] + self.rng.gauss(0.0, 0.12), -0.35, 0.35)
        return (center[0] + fx * tile_size[0], center[1] + fy * tile_size[1])

    def button_point(self, center: tuple[float, float], box: tuple[float, float]) -> tuple[float, float]:
        fx = _clamp(self.rng.gauss(0.0, 0.10), -0.25, 0.25)
        fy = _clamp(self.rng.gauss(0.0, 0.10), -0.25, 0.25)
        return (center[0] + fx * box[0], center[1] + fy * box[1])

    def stroke(
        self,
        x: float,
        y: float,
        hold_ms: int,
        *,
        delay_ms: int = 0,
        drift_px: float = 2.8,
    ) -> list[tuple[int, int, int, int, int, int, int]]:
        """Construit un appui multi-points (delay, x, y, pressure_0_255, major, minor, angle)."""
        hold = max(4, int(round(hold_ms)))
        n_steps = max(2, min(10, int(round(hold / self.STEP_MS)) + 1))
        k = self.width / 900.0
        max_drift = min(3.8, max(0.5, drift_px)) * k
        dx_total = self.rng.uniform(-max_drift, max_drift)
        dy_total = self.rng.uniform(-max_drift, max_drift)

        peak_p = _clamp(self.base_pressure + self.rng.gauss(0.0, 0.09), 0.12, 0.94)
        major_base = _clamp(self.base_major * self.rng.uniform(0.88, 1.12), 18.0 * k, 250.0 * k)
        ratio = _clamp(self.base_ratio + self.rng.gauss(0.0, 0.05), 0.45, 1.10)
        angle = self._angle_for_x(x)

        pts: list[tuple[int, int, int, int, int, int, int]] = []
        prev_t = 0
        for i in range(n_steps):
            frac = i / (n_steps - 1)
            t = int(round(hold * frac))
            if i == 0:
                dt = int(delay_ms)
            else:
                dt = max(1, t - prev_t)
                t = prev_t + dt
            prev_t = t

            bell = 0.42 + 0.58 * math.sin(math.pi * _clamp(frac, 0.05, 0.95))
            press = int(round(_clamp(peak_p * bell * 255.0, 14.0, 248.0)))
            maj = int(round(_clamp(major_base * (0.84 + 0.20 * bell), 16.0, 265.0)))
            minr = int(round(_clamp(maj * ratio, 10.0, 260.0)))
            px, py = self._clamp_xy(x + dx_total * frac, y + dy_total * frac)
            pts.append((dt, px, py, press, maj, minr, angle))
        return pts

    def play(
        self,
        card_center: tuple[float, float],
        tile_center: tuple[float, float],
        card_size: tuple[float, float],
        tile_size: tuple[float, float],
    ) -> list[list[tuple[int, int, int, int, int, int, int]]]:
        """Double-tap humanise cale sur `PLAY_MS = 40 ms` (comme ZilchAI `play_shaped`)."""
        c_pt = self.card_point(card_center, card_size)
        t_pt = self.tile_point(tile_center, tile_size)
        card_hold = int(round(_clamp(self.rng.gauss(15.0, 3.0), 8.0, 22.0)))
        gap = int(round(_clamp(self.rng.gauss(9.0, 3.0), 4.0, 16.0)))
        tile_hold = max(6, PLAY_MS - card_hold - gap)
        return [
            self.stroke(c_pt[0], c_pt[1], card_hold),
            self.stroke(t_pt[0], t_pt[1], tile_hold, delay_ms=gap),
        ]

    def hover(
        self,
        card_center: tuple[float, float],
        card_size: tuple[float, float],
        max_ms: float = 140.0,
    ) -> list[list[tuple[int, int, int, int, int, int, int]]]:
        """Touche legere et discrete sur une carte en main pendant les temps morts."""
        c_pt = self.card_point(card_center, card_size)
        hold = int(round(_clamp(self.rng.gauss(65.0, 22.0), 32.0, min(180.0, float(max_ms)))))
        return [self.stroke(c_pt[0], c_pt[1], hold, drift_px=2.0)]

    def select(
        self,
        card_center: tuple[float, float],
        card_size: tuple[float, float],
    ) -> list[list[tuple[int, int, int, int, int, int, int]]]:
        c_pt = self.card_point(card_center, card_size)
        hold = int(round(_clamp(self.rng.gauss(18.0, 3.5), 10.0, 28.0)))
        return [self.stroke(c_pt[0], c_pt[1], hold)]

    def place(
        self,
        tile_center: tuple[float, float],
        tile_size: tuple[float, float],
    ) -> list[list[tuple[int, int, int, int, int, int, int]]]:
        t_pt = self.tile_point(tile_center, tile_size)
        hold = int(round(_clamp(self.rng.gauss(16.0, 3.0), 10.0, 26.0)))
        return [self.stroke(t_pt[0], t_pt[1], hold)]

    def button(
        self,
        center: tuple[float, float],
        box: tuple[float, float] = (112.0, 112.0),
        hold_ms: float | None = None,
    ) -> list[list[tuple[int, int, int, int, int, int, int]]]:
        pt = self.button_point(center, box)
        hold = int(round(_clamp(self.rng.gauss(46.0, 11.0), 24.0, 80.0))) if hold_ms is None else int(round(hold_ms))
        return [self.stroke(pt[0], pt[1], hold)]

    def drag_path(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        duration_ms: float = 155.0,
        *,
        bend: float = 0.18,
        shake: float = 2.5,
        overshoot_prob: float = 0.30,
    ) -> list[tuple[float, int, int]]:
        """Trajectoire courbe 60 Hz (16 ms/pas) avec courbure +/-18 % et overshoot naturel (ZilchAI)."""
        x0, y0 = float(start[0]), float(start[1])
        x1, y1 = float(end[0]), float(end[1])
        dist = math.hypot(x1 - x0, y1 - y0)
        ms = max(48.0, min(650.0, float(duration_ms)))
        steps = max(4, min(40, int(round(ms / DRAG_STEP_MS))))

        if dist < 1.0:
            ex, ey = self._clamp_xy(x1, y1)
            return [(ms, ex, ey)]

        ux, uy = (x1 - x0) / dist, (y1 - y0) / dist
        nx, ny = -uy, ux
        k = self.width / 900.0
        bow = _clamp(self.rng.gauss(0.0, bend * 0.55), -bend, bend) * dist
        mx, my = (x0 + x1) * 0.5 + nx * bow, (y0 + y1) * 0.5 + ny * bow

        # Overshoot naturel (30 % des drags : depasse jusqu'a 4..11 %, plafonne a 40 px, puis revient sur la cible)
        do_overshoot = dist >= 120.0 and self.rng.random() < overshoot_prob
        over_u = 1.0 + min(self.rng.uniform(0.04, 0.11), 40.0 * k / dist) if do_overshoot else 1.0

        out: list[tuple[float, int, int]] = []
        for i in range(1, steps + 1):
            frac = i / steps
            if do_overshoot:
                # 0..0.80 : accelere et depasse legerement ; 0.80..1.0 : micro-retour precis sur la case
                if frac <= 0.80:
                    s = frac / 0.80
                    u = (s * s * (3.0 - 2.0 * s)) * over_u
                else:
                    s = (frac - 0.80) / 0.20
                    u = over_u + (1.0 - over_u) * (s * s * (3.0 - 2.0 * s))
            else:
                u = frac * frac * (3.0 - 2.0 * frac)

            if u <= 1.0:
                bx = (1.0 - u) ** 2 * x0 + 2.0 * (1.0 - u) * u * mx + u * u * x1
                by = (1.0 - u) ** 2 * y0 + 2.0 * (1.0 - u) * u * my + u * u * y1
            else:
                # Prolongation au-dela de la cible le long de la tangente d'arrivee
                extra = (u - 1.0) * dist
                bx = x1 + ux * extra
                by = y1 + uy * extra

            if i < steps:
                bx += self.rng.gauss(0.0, shake * k)
                by += self.rng.gauss(0.0, shake * k)
            else:
                bx, by = x1, y1
            px, py = self._clamp_xy(bx, by)
            out.append((ms * frac, px, py))
        return out

    def drag_stroke(
        self,
        card_center: tuple[float, float],
        tile_center: tuple[float, float],
        card_size: tuple[float, float],
        tile_size: tuple[float, float],
        duration_ms: float = 155.0,
    ) -> list[list[tuple[int, int, int, int, int, int, int]]]:
        """Glisser-deposer courbe 60 Hz en un seul `stroke` continu avec pression, taille, angle et overshoot."""
        c_pt = self.card_point(card_center, card_size)
        t_pt = self.tile_point(tile_center, tile_size)
        path = self.drag_path(c_pt, t_pt, duration_ms)

        k = self.width / 900.0
        peak_p = _clamp(self.base_pressure + self.rng.gauss(0.0, 0.08), 0.18, 0.92)
        major_base = _clamp(self.base_major * self.rng.uniform(0.88, 1.12), 18.0 * k, 250.0 * k)
        ratio = _clamp(self.base_ratio + self.rng.gauss(0.0, 0.05), 0.45, 1.10)

        sx, sy = self._clamp_xy(c_pt[0], c_pt[1])
        pts: list[tuple[int, int, int, int, int, int, int]] = []
        p0 = int(round(_clamp(peak_p * 0.52 * 255.0, 16.0, 240.0)))
        m0 = int(round(_clamp(major_base * 0.86, 16.0, 265.0)))
        pts.append((0, sx, sy, p0, m0, int(round(_clamp(m0 * ratio, 10.0, 260.0))), self._angle_for_x(sx)))

        prev_t = 0.0
        n = len(path)
        for i, (t_ms, px, py) in enumerate(path):
            dt = max(1, int(round(t_ms - prev_t)))
            prev_t = t_ms
            frac = (i + 1) / n
            bell = 0.52 + 0.48 * math.sin(math.pi * _clamp(frac, 0.08, 0.92))
            press = int(round(_clamp(peak_p * bell * 255.0, 16.0, 248.0)))
            maj = int(round(_clamp(major_base * (0.85 + 0.18 * bell), 16.0, 265.0)))
            minr = int(round(_clamp(maj * ratio, 10.0, 260.0)))
            pts.append((dt, px, py, press, maj, minr, self._angle_for_x(px)))

        return [pts]


def format_stroke_command(strokes: list[list[tuple[int, int, int, int, int, int, int]]]) -> str:
    """Formate une commande `stroke ...` pour `fast_tap` v6+ (sans saut de ligne final)."""
    parts = [
        " ".join(" ".join(str(v) for v in pt) for pt in stroke)
        for stroke in strokes
    ]
    return "stroke " + " | ".join(parts)


def duration_ms(strokes: list[list[tuple[int, int, int, int, int, int, int]]]) -> int:
    if not strokes or not strokes[0]:
        return 0
    total = sum(pt[0] for stroke in strokes for pt in stroke)
    return int(total - strokes[0][0][0])
