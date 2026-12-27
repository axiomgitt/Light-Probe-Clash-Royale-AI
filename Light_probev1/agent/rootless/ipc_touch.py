"""Pilote tactile 100 % sans root ni ADB via MuMu 12 IPC (`external_renderer_ipc.dll`).

Remplace `Touch` / `FastTap` dans `light_bridge.py` :
- ZERO root Android, ZERO ADB, ne deplace jamais la souris Windows,
- fonctionne meme si MuMu est recouvert ou reduit,
- integre l'humanisateur `human_touch.HumanFinger` (double-tap 40 ms avec jitter borne,
  drags courbes 60 Hz avec overshoot naturel, hover discret, et overlay `overlay_touch.json`),
- fournit `screencap_rgba()` via IPC (~2 ms) pour `MatchAutomator` et `lucky_chest`.
"""
from __future__ import annotations

import collections
import functools
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .mumu_ipc import MuMuIpcClient, find_mumu_ipc_dll

HERE = Path(__file__).resolve().parent.parent  # agent/

# Pose d'une carte : (attente en plus entre les deux touchers, duree minimale de chaque toucher), en ms.
# Le premier reglage est celui de fast_tap (root) : 16 / 8 / 16 ms, 0,3 % de poses perdues sur 4 581. Le dernier est
# l'ancien reglage du mode Rootless, environ 45 ms plus lent. On passe au suivant si le jeu perd des touchers.
PLAY_TIMINGS = ((0, 16), (16, 20), (32, 24))
LOST_WINDOW, LOST_MAX = 12, 2         # 2 poses perdues sur les 12 dernieres : touchers plus lents

DEFAULT_MUMU_DIRS = (
    r"C:\Program Files\Netease\MuMuPlayer\nx_main",
    r"C:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell",
    r"C:\Program Files\Netease\MuMu Player 12\shell",
    r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\nx_main",
)


def discover_mumu_dir() -> Path | None:
    """Trouve le dossier d'installation MuMu 12 (env, processus actif, ou chemins standards)."""
    env_dir = os.environ.get("LIGHT_MUMU_DIR")
    if env_dir and find_mumu_ipc_dll(env_dir):
        return Path(env_dir)
    for cand in DEFAULT_MUMU_DIRS:
        if find_mumu_ipc_dll(cand):
            return Path(cand)
    # Fallback : interroge les processus MuMu actifs (preferer nx_main a nx_device/<ver>/shell pour nemu_connect)
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process MuMuNxMain,MuMuNxDevice -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Path"],
            capture_output=True, text=True, timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout or ""
        fallback: Path | None = None
        for line in out.splitlines():
            p = Path(line.strip())
            if not p.is_file():
                continue
            # If the process is under .../nx_device/<ver>/shell/, prefer .../nx_main when present.
            for anc in p.parents:
                nx_main = anc / "nx_main"
                if nx_main.is_dir() and find_mumu_ipc_dll(nx_main):
                    return nx_main
            if fallback is None and find_mumu_ipc_dll(p.parent):
                fallback = p.parent
        if fallback is not None:
            return fallback
    except Exception:
        pass
    return None


def _bridge_error(msg: str) -> Exception:
    from .rootless_probe import _bridge_error as make
    return make(msg)


def _guarded(fn):
    """Un toucher rate (MuMu redemarre) reconnecte l'IPC au lieu de planter la session.

    Le geste n'est pas rejoue : la confirmation de pose du bridge le voit comme rate et decide.
    """
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if self.dry_run:
            return fn(self, *args, **kwargs)
        with self.gesture_lock:
            if self._client is None:
                self._reconnect()
            try:
                return fn(self, *args, **kwargs)
            except (RuntimeError, OSError) as err:
                print(f"[TOUCH-IPC] touch failed ({err}): reconnecting to MuMu...", flush=True)
                self._release()
                self._reconnect()
                return self._failed_record(fn.__name__)
    return wrapper


class IpcTouch:
    """Drop-in sans root pour `light_bridge.Touch`, pilote par `MuMuIpcClient`."""

    def __init__(
        self,
        geometry: Any,
        *,
        dry_run: bool = False,
        mumu_dir: str | Path | None = None,
        instance_index: int = 0,
        pause_ms: int = 12,
    ) -> None:
        self.adb = ""
        self.serial = f"mumu-ipc:{instance_index}"
        self.geometry = geometry
        self.dry_run = bool(dry_run)
        self.pause_ms = int(pause_ms)
        self.log: list[dict] = []
        self.last_play: float = 0.0
        self.timing = len(PLAY_TIMINGS) - 1 if os.environ.get("LIGHT_IPC_TIMING", "").lower() == "safe" else 0
        self._results: collections.deque = collections.deque(maxlen=LOST_WINDOW)
        self._counts = (0, 0)
        self._overlay_trails_buf: list[dict] = []
        self._human = self._init_humanizer()
        self._hover_enabled = os.environ.get("LIGHT_HUMAN_HOVER", "1") != "0"
        self._next_hover_at = time.monotonic() + (
            self._human.rng.uniform(4.0, 9.0) if self._human is not None else 9999.0
        )
        try:
            self._human_drag_rate = max(0.0, min(1.0, float(os.environ.get("LIGHT_HUMAN_DRAG_RATE", "0") or 0)))
        except ValueError:
            self._human_drag_rate = 0.0

        self._mumu_dir = mumu_dir
        self._instance_index = int(instance_index)
        self._client: MuMuIpcClient | None = None
        self.gesture_lock = threading.RLock()     # tenu pendant un geste : Stop attend que le doigt soit leve
        self._ipc_size: tuple[int, int] = (int(geometry.width), int(geometry.height))
        if not self.dry_run:
            try:
                self._connect_ipc()
            except Exception as err:
                raise _bridge_error(f"MuMu touch control is not available: {err}") from err

    def _connect_ipc(self) -> None:
        self.close()
        root = Path(self._mumu_dir) if self._mumu_dir else discover_mumu_dir()
        if root is None:
            raise RuntimeError("MuMu Player 12 was not found (external_renderer_ipc.dll). If MuMu is installed in "
                               "another folder, set the LIGHT_MUMU_DIR variable (see README).")
        client = MuMuIpcClient(root, index=self._instance_index)
        try:
            client.connect()
            self._ipc_size = client.display_size()
        except Exception:
            client.close()
            raise
        self._client = client
        print(f"[TOUCH-IPC] connected (rootless, display={self._ipc_size[0]}x{self._ipc_size[1]})", flush=True)

    def _reconnect(self) -> None:
        for attempt in range(3):
            try:
                self._connect_ipc()
                return
            except Exception as err:
                last = err
                if attempt < 2:
                    time.sleep(1.0)
        raise _bridge_error(f"MuMu touch control lost: {last}")

    def _release(self) -> None:
        """Leve le doigt si un geste a ete coupe."""
        try:
            if self._client is not None:
                self._client.touch_up()
        except Exception:
            pass

    def _failed_record(self, name: str):
        if name == "maybe_hover":
            return False
        if name not in ("play", "activate_ability"):
            return None
        record = {"mode": "ipc_failed", "failed": True, "dry_run": False}
        self.last_play = time.monotonic()
        self.log.append(record)
        return record

    def _init_humanizer(self):
        if os.environ.get("LIGHT_HUMAN_TOUCH", "1") == "0":
            return None
        try:
            import human_touch
            return human_touch.HumanFinger(self.geometry.width, self.geometry.height)
        except Exception:
            return None

    def _scale_xy(self, x: float, y: float) -> tuple[int, int]:
        iw, ih = self._ipc_size
        sx = int(round(max(0.0, min(iw - 1.0, float(x) * iw / max(1, self.geometry.width)))))
        sy = int(round(max(0.0, min(ih - 1.0, float(y) * ih / max(1, self.geometry.height)))))
        return sx, sy

    def _card_size(self) -> tuple[float, float]:
        dx = abs(self.geometry.card_point(1)[0] - self.geometry.card_point(0)[0])
        cw = dx * 0.85 if dx > 0 else self.geometry.width * 0.15
        ch = self.geometry.height * 0.065
        return (cw, ch)

    def _tile_size(self) -> tuple[float, float]:
        left = self.geometry.tap_left if self.geometry.tap_left is not None else self.geometry.arena_left
        right = self.geometry.tap_right if self.geometry.tap_right is not None else self.geometry.arena_right
        top = self.geometry.tap_top if self.geometry.tap_top is not None else self.geometry.arena_top
        bottom = self.geometry.tap_bottom if self.geometry.tap_bottom is not None else self.geometry.arena_bottom
        return ((right - left) / 18.0, (bottom - top) / 32.0)

    def _emit_touch_overlay(
        self,
        mode: str,
        card: tuple[int, int] | None,
        arena: tuple[int, int] | None,
        strokes: list | None = None,
    ) -> None:
        try:
            if not (HERE / "overlay_trails.flag").exists():
                return
            pts: list[list[int]] = []
            if strokes:
                for st in strokes:
                    for p in st:
                        pts.append([int(p[1]), int(p[2]), int(p[3]), int(p[4])])
            elif card and arena:
                pts = [[int(card[0]), int(card[1]), 140, 80], [int(arena[0]), int(arena[1]), 140, 80]]
            elif arena:
                pts = [[int(arena[0]), int(arena[1]), 140, 80]]
            now = time.time()
            self._overlay_trails_buf.append({
                "t": now,
                "w": int(self.geometry.width),
                "h": int(self.geometry.height),
                "mode": mode,
                "card": list(card) if card else None,
                "arena": list(arena) if arena else None,
                "points": pts,
            })
            self._overlay_trails_buf = [g for g in self._overlay_trails_buf[-8:] if now - g["t"] <= 4.0]
            out_path = HERE / "overlay_touch.json"
            tmp = out_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"t": now, "gestures": self._overlay_trails_buf}), "utf-8")
            os.replace(tmp, out_path)
        except Exception:
            pass

    def _ipc_stroke(self, stroke: list[tuple[int, int, int, int, int, int, int]], *, min_hold_ms: float = 24.0) -> None:
        if self._client is None or not stroke:
            return
        t_start = time.perf_counter()
        for idx, pt in enumerate(stroke):
            dt_ms, x, y = int(pt[0]), pt[1], pt[2]
            if dt_ms > 0:
                time.sleep(min(dt_ms / 1000.0, 0.08))
            sx, sy = self._scale_xy(x, y)
            self._client.touch_down(sx, sy)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        if elapsed_ms < min_hold_ms:
            time.sleep((min_hold_ms - elapsed_ms) / 1000.0)
        self._client.touch_up()

    @_guarded
    def tap(self, x: int, y: int) -> None:
        self._tap(x, y)

    def _tap(self, x: int, y: int) -> None:
        """Sans protection : dans un geste plus long, l'erreur doit remonter pour que le geste soit note rate."""
        if self.dry_run or self._client is None:
            return
        if self._human is not None:
            for st in self._human.button((x, y)):
                self._ipc_stroke(st)
            return
        sx, sy = self._scale_xy(x, y)
        self._client.touch_down(sx, sy)
        time.sleep(0.022)
        self._client.touch_up()

    def _hold(self, point: tuple[int, int], hold_ms: float) -> None:
        self._client.touch_down(*self._scale_xy(*point))
        time.sleep(hold_ms / 1000.0)
        self._client.touch_up()

    def raw_tap(self, x: int, y: int) -> None:
        self.tap(int(x), int(y))

    @_guarded
    def swipe(self, x0: int, y0: int, x1: int, y1: int, duration_ms: int = 180) -> None:
        self._swipe(x0, y0, x1, y1, duration_ms)

    def _swipe(self, x0: int, y0: int, x1: int, y1: int, duration_ms: int = 180) -> None:
        if self.dry_run or self._client is None:
            return
        if self._human is not None:
            path = self._human.drag_path((x0, y0), (x1, y1), float(duration_ms))
            sx, sy = self._scale_xy(x0, y0)
            self._client.touch_down(sx, sy)
            prev_t = 0.0
            for t_ms, px, py in path:
                dt = (t_ms - prev_t) / 1000.0
                if dt > 0:
                    time.sleep(min(dt, 0.05))
                prev_t = t_ms
                self._client.touch_down(*self._scale_xy(px, py))
            time.sleep(0.008)
            self._client.touch_up()
            return
        steps = max(4, int(duration_ms // 16))
        for i in range(steps + 1):
            u = i / steps
            px = x0 + (x1 - x0) * u
            py = y0 + (y1 - y0) * u
            self._client.touch_down(*self._scale_xy(px, py))
            time.sleep(0.016)
        self._client.touch_up()

    def new_round(self) -> None:
        """Next round of a duel: a card tapped as the last one ended was not lost by the touches."""
        self._results.clear()
        self._counts = (0, 0)

    def note_results(self, confirmed: int, lost: int) -> None:
        """Compteurs du match (poses confirmees, poses perdues) : des poses perdues ralentissent les touchers."""
        before = self._counts if confirmed >= self._counts[0] and lost >= self._counts[1] else (0, 0)   # nouveau match
        self._counts = (confirmed, lost)
        self._results.extend([0] * (confirmed - before[0]) + [1] * (lost - before[1]))
        if sum(self._results) >= LOST_MAX and self.timing < len(PLAY_TIMINGS) - 1:
            self.timing += 1
            self._results.clear()
            print(f"[TOUCH-IPC] cards were lost: slower touches from now on (level {self.timing})", flush=True)

    @_guarded
    def play(self, owner: int, hand_index: int, col: int, row: int, *, use_swipe: bool = True,
             offset: tuple[float, float] | None = None) -> dict:
        card = self.geometry.card_point(hand_index)
        arena = self.geometry.arena_point(col, row, owner, offset)
        record = {"card": card, "arena": arena, "hand_index": hand_index, "cell": (col, row),
                  "dry_run": self.dry_run, "mode": ("ipc_drag" if use_swipe else "ipc_human")}
        extra_gap_ms, hold_ms = PLAY_TIMINGS[self.timing]
        used_strokes = None
        if not self.dry_run and self._client is not None:
            if self._human is not None:
                use_curved_drag = use_swipe or (
                    self._human_drag_rate > 0.0
                    and self._human.rng.random() < self._human_drag_rate
                )
                if use_curved_drag:
                    strokes = self._human.drag_stroke(
                        card, arena, self._card_size(), self._tile_size(),
                        self._human.rng.uniform(135.0, 195.0),
                    )
                    self._ipc_stroke(strokes[0])
                    record["mode"] = "ipc_human_drag"
                    used_strokes = strokes
                else:
                    strokes = self._human.play(card, arena, self._card_size(), self._tile_size())
                    for s_idx, st in enumerate(strokes):
                        if s_idx > 0 and extra_gap_ms:
                            time.sleep(extra_gap_ms / 1000.0)
                        self._ipc_stroke(st, min_hold_ms=hold_ms)
                    record["timing"] = self.timing
                    record["mode"] = "ipc_human"
                    used_strokes = strokes
            else:
                if use_swipe:
                    self._swipe(card[0], card[1], arena[0], arena[1], 160)
                    record["mode"] = "ipc_drag"
                else:
                    self._hold(card, hold_ms)
                    time.sleep((8 + extra_gap_ms) / 1000.0)
                    self._hold(arena, hold_ms)
                    record["timing"] = self.timing
                    record["mode"] = "ipc_tap"
            self.last_play = time.monotonic()
            self._emit_touch_overlay(record["mode"], card, arena, used_strokes)
        self.log.append(record)
        return record

    @_guarded
    def maybe_hover(self) -> bool:
        if self.dry_run or not self._hover_enabled or self._human is None or self._client is None:
            return False
        now = time.monotonic()
        if now < self._next_hover_at or (now - self.last_play) < 2.2:
            return False
        self._next_hover_at = now + self._human.rng.uniform(5.0, 12.0)
        slot = self._human.rng.randint(0, 3)
        card = self.geometry.card_point(slot)
        strokes = self._human.hover(card, self._card_size())
        self._ipc_stroke(strokes[0])
        self._emit_touch_overlay("ipc_hover", card, None, strokes)
        return True

    @_guarded
    def activate_ability(self, source_entity: int | None = None, slot: int = 1) -> dict:
        pt = self.geometry.ability_point(slot)
        record = {"ability": pt, "slot": slot, "source_entity": source_entity,
                  "dry_run": self.dry_run, "mode": "ipc_tap"}
        if not self.dry_run:
            self._tap(pt[0], pt[1])
            self.last_play = time.monotonic()
        self.log.append(record)
        return record

    def screencap_rgba(self) -> tuple[int, int, bytes] | None:
        """Capture ecran rapide (~2 ms) via IPC MuMu, compatible `MatchAutomator._screen()`."""
        if self.dry_run or self._client is None:
            return None
        for attempt in range(2):
            try:
                import numpy as np
                rgb = self._client.capture_rgb()
                h, w, _ = rgb.shape
                alpha = np.full((h, w, 1), 255, dtype=np.uint8)
                rgba = np.concatenate((rgb, alpha), axis=2)
                return (int(w), int(h), rgba.tobytes())
            except Exception:
                if attempt == 0:
                    try:
                        self._connect_ipc()
                    except Exception:
                        return None
                else:
                    return None
        return None

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
