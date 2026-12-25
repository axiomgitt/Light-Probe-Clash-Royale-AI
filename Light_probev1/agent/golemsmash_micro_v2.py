# GolemSmash placement helper
from __future__ import annotations
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence
import numpy as np
COLS = 18
ROWS = 32
TILES = COLS * ROWS
HAND_SLOTS = 4
WAIT = 0
FIRST_ABILITY = 1 + HAND_SLOTS * TILES
HEADER_INTS = 224
MAX_ENTITIES = 200
ENTITY_INTS = 34
ELIXIR_SCALE = 10000.0
H_ELIXIR = 2
H_ELIXIR_RESERVED = 3
H_HAND_CARD = 7
H_TOWERS = 36
H_ENTITY_COUNT = 48
H_TICK = 0
H_PENDING_COUNT = 53
H_PENDING = 65
PENDING_ROWS = 4
PENDING_INTS = 4
H_ENEMY_PLAY_COUNT = 114
H_ENEMY_ELIXIR = 115
H_ENEMY_PLAYS = 116
ENEMY_PLAY_ROWS = 8
ENEMY_PLAY_INTS = 9
E_KIND = 1
E_SIDE = 2
E_ROW = 3
E_X = 4
E_Y = 5
E_HP = 6
E_MAX_HP = 7
E_STATE = 9
E_FLAGS = 10
E_DEPLOY_MS = 17
KIND_CHARACTER = 1
KIND_TOWER = 2
KIND_PROJECTILE = 3
KIND_AREA = 4
F_ALIVE = 1 << 0
F_CLOAKED = 1 << 2
F_FLYING = 1 << 4
F_BUILDING = 1 << 5
ST_MOVING = 1
ST_ATTACKING = 2
ST_DEPLOYING = 4
ST_CASTING = 10
DEFAULT_HOG_BANDS_JSON = Path(__file__).resolve().parent / 'hog_bands_v26.json'
DEFAULT_BANDIT_TABLE_JSON = Path(__file__).resolve().parent / 'bandit_table.json'

@dataclass
class MicroRefinerV2Cfg:
    name: str = 'micro_v2_11_4side_universal'
    enable_mp_hogs: bool = True
    enable_bomber_sb: bool = True
    enable_bomber_bandit: bool = True
    enable_bomber_bandit_king: bool = True
    bandit_king_enemy_elixir: float = 4.0
    enable_bomber_bandit_early: bool = False
    enable_fb_aq: bool = True
    enable_solo_lane_filter: bool = True
    enable_sb_timing_hold: bool = False
    enable_aq_timing_hold: bool = False
    enable_stateful_aq_hold: bool = False
    initiate_mp_hogs: bool = False
    initiate_bomber_sb: bool = False
    initiate_fb_aq: bool = False
    initiate_bomber_bandit: bool = False
    extra_latency_ticks: float | None = None
    extra_latency_y_ticks: float | None = None
    extra_latency_hog_age_ticks: float | None = None
    universal_4side_evo_sb: bool = True
    universal_4side_hogs: bool = True
    hog_bands_json: Path | None = DEFAULT_HOG_BANDS_JSON
    bandit_table_json: Path | None = DEFAULT_BANDIT_TABLE_JSON

    @property
    def any_initiate(self) -> bool:
        return bool(self.initiate_mp_hogs or self.initiate_bomber_sb or self.initiate_fb_aq or self.initiate_bomber_bandit)

    @property
    def eff_y_latency_ticks(self) -> float:
        if self.extra_latency_y_ticks is not None:
            return max(0.0, float(self.extra_latency_y_ticks))
        if self.extra_latency_ticks is not None:
            return max(0.0, float(self.extra_latency_ticks))
        return 0.0

    @property
    def eff_hog_age_latency_ticks(self) -> float:
        if self.extra_latency_hog_age_ticks is not None:
            return max(0.0, float(self.extra_latency_hog_age_ticks))
        if self.extra_latency_ticks is not None:
            return max(0.0, float(self.extra_latency_ticks))
        return 0.0

@dataclass
class MicroRefinerV2Stats:
    mp_hogs_std_overrides: int = 0
    mp_hogs_evo_overrides: int = 0
    mp_hogs_skipped_cluttered: int = 0
    mp_hogs_skipped_walkin: int = 0
    bomber_sb_std_overrides: int = 0
    bomber_sb_evo_overrides: int = 0
    bomber_sb_skipped_cluttered: int = 0
    bomber_sb_holds: int = 0
    bomber_bandit_overrides: int = 0
    bomber_bandit_king_overrides: int = 0
    bomber_bandit_skipped_cluttered: int = 0
    fb_aq_overrides: int = 0
    fb_aq_reactive_cloak_overrides: int = 0
    fb_aq_skipped_cluttered: int = 0
    fb_aq_holds: int = 0
    mp_hogs_initiates: int = 0
    bomber_sb_initiates: int = 0
    fb_aq_initiates: int = 0
    bomber_bandit_initiates: int = 0

    def to_dict(self) -> dict[str, int]:
        return {'mp_hogs_std_overrides': self.mp_hogs_std_overrides, 'mp_hogs_evo_overrides': self.mp_hogs_evo_overrides, 'mp_hogs_skipped_cluttered': self.mp_hogs_skipped_cluttered, 'mp_hogs_skipped_walkin': self.mp_hogs_skipped_walkin, 'bomber_sb_std_overrides': self.bomber_sb_std_overrides, 'bomber_sb_evo_overrides': self.bomber_sb_evo_overrides, 'bomber_sb_skipped_cluttered': self.bomber_sb_skipped_cluttered, 'bomber_sb_holds': self.bomber_sb_holds, 'bomber_bandit_overrides': self.bomber_bandit_overrides, 'bomber_bandit_king_overrides': self.bomber_bandit_king_overrides, 'bomber_bandit_skipped_cluttered': self.bomber_bandit_skipped_cluttered, 'fb_aq_overrides': self.fb_aq_overrides, 'fb_aq_reactive_cloak_overrides': self.fb_aq_reactive_cloak_overrides, 'fb_aq_skipped_cluttered': self.fb_aq_skipped_cluttered, 'fb_aq_holds': self.fb_aq_holds, 'mp_hogs_initiates': self.mp_hogs_initiates, 'bomber_sb_initiates': self.bomber_sb_initiates, 'fb_aq_initiates': self.fb_aq_initiates, 'bomber_bandit_initiates': self.bomber_bandit_initiates}
_BOMBER_PLAIN_TABLE: dict[int, list[tuple[float, float, list[tuple[int, int]]]]] = {0: [(13.8, 15.3, [(4, 1), (4, 2)]), (9.8, 10.7, [(4, 4), (3, 4)])], 1: [(12.38, 13.0, [(4, 2), (4, 3)])], 2: [(12.5, 13.7, [(4, 2), (4, 3)]), (10.7, 12.5, [(4, 3), (3, 4)]), (9.9, 10.7, [(3, 4), (4, 4)])], 3: [(10.0, 10.8, [(1, 6)])], 4: [(11.4, 12.6, [(6, 3), (5, 3)]), (9.9, 10.5, [(5, 4), (4, 4)])], 5: [(12.2, 15.6, [(4, 2), (3, 4)]), (9.8, 10.7, [(0, 5), (1, 4)])], 6: [(9.8, 13.6, [(3, 4), (0, 5), (5, 3)])], 7: [(12.6, 16.8, [(1, 2), (2, 2)]), (9.4, 10.7, [(1, 6), (1, 5)])], 8: [(12.1, 16.0, [(2, 2), (3, 1)]), (9.6, 11.7, [(1, 5), (0, 5)])]}
_BOMBER_EVO_UNIVERSAL_TABLE: dict[int, list[tuple[float, float, list[tuple[int, int]]]]] = {0: [(12.2, 12.57, [(4, 2)])], 1: [(12.2, 12.57, [(4, 2)])], 2: [(12.2, 12.57, [(4, 2)])], 3: [(12.2, 12.57, [(4, 2)]), (11.1, 11.6, [(4, 4)])], 4: [], 5: [], 6: [], 7: [], 8: []}
_BOMBER_EVO_TABLE: dict[int, list[tuple[float, float, list[tuple[int, int]]]]] = {0: [(13.6, 14.5, [(0, 6), (1, 5)]), (11.5, 12.2, [(5, 3), (6, 3)])], 1: [(12.3, 13.0, [(6, 3), (5, 3)]), (11.3, 12.1, [(5, 3), (3, 4)])], 2: [(15.5, 16.4, [(0, 5), (0, 4)]), (11.8, 12.6, [(6, 3), (0, 3)])], 3: [(15.2, 17.5, [(4, 2), (3, 3)]), (11.1, 11.6, [(4, 4), (3, 4)])], 4: [(12.9, 15.9, [(3, 4), (3, 3)]), (11.1, 11.7, [(4, 4), (3, 4)])], 5: [(13.6, 15.7, [(3, 4), (1, 5)]), (12.6, 13.6, [(1, 5), (3, 4)])], 6: [(13.5, 15.8, [(3, 4), (1, 5)]), (12.5, 13.5, [(1, 5), (3, 4)])], 7: [(13.6, 14.8, [(3, 4), (2, 4)]), (12.5, 13.6, [(2, 4), (3, 4)])], 8: [(13.1, 14.1, [(3, 4), (2, 4)]), (12.3, 13.1, [(2, 4), (3, 4)])]}
_HOG_BRIDGE_BANDS: dict[tuple[bool, int], list[tuple[int, int]]] = {(False, 2): [(0, 11), (0, 11), (0, 12), (1, 11), (2, 10), (2, 9), (2, 9), (3, 11), (3, 9), (4, 8), (4, 8), (3, 9), (5, 6), (2, 10), (5, 6), (5, 8), (5, 7), (5, 8)], (False, 3): [(3, 13), (3, 9), (3, 12), (3, 11), (3, 11), (3, 9), (3, 11), (4, 8), (3, 8), (2, 8), (0, 7), (0, 7), (0, 7), (1, 8), (1, 8), (1, 8), (1, 8), (1, 8)], (False, 4): [(2, 12), (1, 8), (3, 9), (5, 11), (2, 8), (3, 10), (2, 8), (3, 8), (3, 8), (3, 9), (0, 5), (0, 6), (1, 6), (1, 6), (2, 9), (2, 10), (0, 6), (0, 6)], (False, 5): [(3, 8), (3, 9), (3, 8), (3, 11), (5, 7), (3, 10), (4, 8), (4, 8), (3, 8), (3, 8), (4, 8), (3, 8), (4, 9), (5, 5), (5, 6), (5, 9), (5, 5), (5, 5)], (False, 6): [(3, 8), (6, 6), (2, 11), (1, 11), (5, 7), (3, 10), (1, 9), (3, 9), (4, 8), (3, 8), (4, 9), (4, 9), (4, 9), (5, 6), (5, 6), (5, 7), (5, 7), (4, 8)], (False, 7): [(3, 8), (3, 8), (3, 9), (3, 9), (3, 10), (3, 9), (3, 8), (3, 8), (3, 8), (3, 8), (3, 8), (3, 8), (3, 8), (3, 8), (2, 8), (3, 8), (1, 7), (2, 8)], (True, 2): [(6, 5), (5, 5), (5, 6), (5, 6), (3, 8), (5, 7), (4, 8), (3, 9), (3, 8), (3, 9), (4, 8), (4, 8), (1, 8), (3, 9), (1, 8), (1, 8), (1, 8), (1, 10)], (True, 3): [(5, 6), (5, 6), (5, 7), (5, 7), (4, 9), (4, 8), (3, 8), (4, 9), (3, 9), (3, 10), (4, 9), (3, 9), (3, 9), (1, 8), (1, 8), (0, 7), (1, 6), (1, 10)], (True, 4): [(7, 6), (6, 10), (4, 10), (6, 10), (6, 7), (5, 11), (0, 9), (5, 8), (2, 10), (2, 10), (2, 10), (4, 8), (3, 10), (6, 9), (3, 11), (4, 10), (4, 10), (3, 10)], (True, 5): [(0, 6), (1, 6), (5, 6), (1, 7), (5, 7), (0, 8), (1, 8), (4, 8), (4, 8), (4, 8), (4, 8), (4, 8), (4, 8), (4, 8), (3, 10), (0, 7), (2, 8), (1, 9)], (True, 6): [(0, 5), (0, 6), (1, 6), (0, 7), (1, 7), (1, 7), (1, 8), (1, 8), (1, 9), (5, 8), (1, 9), (4, 8), (4, 9), (4, 9), (0, 7), (3, 10), (2, 9), (3, 10)], (True, 7): [(0, 5), (1, 5), (0, 6), (1, 6), (5, 6), (1, 7), (5, 7), (5, 8), (2, 8), (3, 8), (5, 7), (2, 9), (3, 9), (2, 9), (3, 10), (4, 11), (4, 10), (4, 10)]}
_BANDIT_BRIDGE_TABLE: dict[int, tuple[tuple[int, int, list[tuple[int, int]]], tuple[int, int, list[tuple[int, int]]], list[tuple[int, int, list[tuple[int, int]]]]]] = {2: ((40, 46, [(2, 9), (4, 9)]), (47, 48, [(7, 8)]), [(46, 48, [(7, 8)]), (33, 36, [(8, 8)])]), 3: ((38, 44, [(2, 9), (4, 9)]), (45, 46, [(7, 8)]), [(44, 46, [(7, 8)]), (31, 34, [(8, 8)])]), 4: ((40, 46, [(4, 9), (2, 9)]), (47, 48, [(8, 8), (7, 8)]), [(43, 48, [(8, 8), (7, 8)]), (41, 42, [(7, 8)])]), 5: ((45, 52, [(4, 9), (2, 9)]), (53, 54, [(8, 8), (7, 8)]), [(50, 54, [(8, 8), (7, 8)]), (47, 49, [(7, 8)])]), 6: ((55, 62, [(4, 9), (2, 9)]), (63, 64, [(8, 8), (7, 8)]), [(60, 64, [(8, 8), (7, 8)]), (57, 59, [(7, 8)])]), 7: ((66, 72, [(4, 9), (2, 9)]), (73, 75, [(8, 8), (7, 8)]), [(73, 75, [(8, 8), (7, 8)]), (67, 72, [(7, 8)])]), 8: ((77, 83, [(4, 9), (2, 9)]), (84, 86, [(8, 8), (7, 8)]), [(81, 86, [(8, 8), (7, 8)]), (78, 80, [(7, 8)])])}

class MicroRefinerV2:

    def __init__(self, vocab_names: Sequence[str], cfg: MicroRefinerV2Cfg | None=None) -> None:
        self.cfg = cfg if cfg is not None else MicroRefinerV2Cfg()
        self.vnames = list(vocab_names)
        v2i = {n: i for (i, n) in enumerate(self.vnames)}
        self.cid_mp = v2i.get('MiniPekka', -1)
        self.cid_bomber = v2i.get('Bomber', -1)
        self.cid_fireball = v2i.get('Fireball', -1)
        self.cid_sb_card = v2i.get('SkeletonBalloon', -1)
        self.cid_rhogs_card = v2i.get('RoyalHogs', -1)
        self.cid_bandit_card = v2i.get('Assassin', -1)
        self.row_rhogs_std = {v2i[n] for n in ('RoyalHog',) if n in v2i}
        self.row_rhogs_evo_fly = {v2i[n] for n in ('RoyalHog_EV1',) if n in v2i}
        self.row_rhogs_evo_gnd = {v2i[n] for n in ('RoyalHog_EV1_Grounded',) if n in v2i}
        self.row_rhogs_all = self.row_rhogs_std | self.row_rhogs_evo_fly | self.row_rhogs_evo_gnd
        self.row_sb_std = {v2i[n] for n in ('SkeletonBalloon',) if n in v2i}
        self.row_sb_evo = {v2i[n] for n in ('SkeletonBalloon_EV1',) if n in v2i}
        self.row_sb_all = self.row_sb_std | self.row_sb_evo
        self.row_aq_std = {v2i[n] for n in ('ArcherQueen',) if n in v2i}
        self.row_aq_evo = {v2i[n] for n in ('ArcherQueen_EV1',) if n in v2i}
        self.row_aq_all = self.row_aq_std | self.row_aq_evo
        self.row_aq_ranger = {v2i[n] for n in ('ArcherQueen_EV1_Ranger',) if n in v2i}
        self.row_bandit = {v2i[n] for n in ('Assassin',) if n in v2i}
        self._hog_bands_ext: dict[tuple[bool, int, int], list[list[tuple[int, int]]]] = {}
        self._load_hog_bands_json(self.cfg.hog_bands_json)
        self._bandit_xbins: tuple[float, float, float] = (3.2, 3.55, 3.95)
        self._bandit_walk: dict[str, dict[str, Any]] = {}
        self._bandit_stand: dict[str, dict[str, Any]] = {}
        self._load_bandit_table_json(self.cfg.bandit_table_json)
        self._pending_aq_fb: dict[str, Any] | None = None

    def reset_episode(self) -> None:
        self._pending_aq_fb = None

    @staticmethod
    def _has_own_pending_in_lane(obs: np.ndarray, right_lane: bool, y_min: float=1.5, y_max: float=18.5) -> bool:
        cnt = min(int(obs[H_PENDING_COUNT]), PENDING_ROWS)
        for i in range(cnt):
            b = H_PENDING + i * PENDING_INTS
            if int(obs[b]) < 0:
                continue
            px = int(obs[b + 1]) / 1000.0
            py = int(obs[b + 2]) / 1000.0
            if (px >= 9.0) == right_lane and y_min <= py <= y_max:
                return True
        return False

    def _load_hog_bands_json(self, path: Path | None) -> None:
        if path is None:
            return
        candidates = [Path(path), Path(__file__).resolve().parent / 'hog_bands_v26.json', Path(__file__).resolve().parent / 'hog_bands.json']
        p = next((c for c in candidates if c.is_file()), None)
        if p is None:
            return
        try:
            raw = json.loads(p.read_text(encoding='utf-8'))
        except Exception:
            return
        entries = raw.get('spawns', raw) if isinstance(raw, dict) else raw
        if isinstance(entries, dict):
            for (k, v) in entries.items():
                if not isinstance(v, (dict, list)):
                    continue
                parts = str(k).split('_')
                if len(parts) >= 3:
                    is_evo = 'EV1' in str(k).upper()
                    try:
                        (sx, sy) = (int(parts[-2]), int(parts[-1]))
                    except ValueError:
                        continue
                    bands = v.get('bands', []) if isinstance(v, dict) else v
                    tiles = self._parse_band_tiles(bands)
                    if tiles:
                        self._hog_bands_ext[is_evo, sx, sy] = tiles
        elif isinstance(entries, list):
            for rec in entries:
                if not isinstance(rec, dict):
                    continue
                card = str(rec.get('card', ''))
                is_evo = card.endswith('EV1')
                if 'spawn_x' in rec and 'spawn_y' in rec:
                    (sx, sy) = (int(rec['spawn_x']), int(rec['spawn_y']))
                    tiles = self._parse_band_tiles(rec.get('bands', []))
                    if tiles:
                        self._hog_bands_ext[is_evo, sx, sy] = tiles

    @staticmethod
    def _parse_band_tiles(bands: Any) -> list[list[tuple[int, int]]]:
        out: list[list[tuple[int, int]]] = []
        if not isinstance(bands, list):
            return out
        for b in bands:
            band_tiles: list[tuple[int, int]] = []
            if isinstance(b, dict):
                tls = b.get('tiles')
                if isinstance(tls, list) and tls:
                    for tl in tls:
                        if isinstance(tl, (list, tuple)) and len(tl) == 2:
                            band_tiles.append((int(tl[0]), int(tl[1])))
                else:
                    tl = b.get('tile') or b.get('best_tile')
                    if isinstance(tl, (list, tuple)) and len(tl) == 2:
                        band_tiles.append((int(tl[0]), int(tl[1])))
                    elif 'tile_x' in b and 'tile_y' in b:
                        band_tiles.append((int(b['tile_x']), int(b['tile_y'])))
            elif isinstance(b, (list, tuple)) and len(b) == 2:
                band_tiles.append((int(b[0]), int(b[1])))
            out.append(band_tiles)
        return out

    def _load_bandit_table_json(self, path: Path | None) -> None:
        if path is None:
            return
        candidates = [Path(path), Path(__file__).resolve().parent / 'bandit_table.json']
        p = next((c for c in candidates if c.is_file()), None)
        if p is None:
            return
        try:
            raw = json.loads(p.read_text(encoding='utf-8'))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        xb = raw.get('xbins')
        if isinstance(xb, list) and len(xb) == 3:
            self._bandit_xbins = (float(xb[0]), float(xb[1]), float(xb[2]))
        walk = raw.get('walk')
        if isinstance(walk, dict):
            self._bandit_walk = walk
        stand = raw.get('stand')
        if isinstance(stand, dict):
            self._bandit_stand = stand

    def _lookup_bandit_table(self, ax_c: float, bn_y: float, ay_sim: float, is_deploying: bool, bn_dep_ms: int, rec_bn: tuple[float, float, int] | None, prefer_king: bool) -> tuple[list[tuple[int, int]], bool] | None:
        if not self._bandit_walk and (not self._bandit_stand):
            return None
        entry: dict[str, Any] | None = None
        if is_deploying:
            bn_sx: int | None = None
            tap_eff: int | None = None
            if rec_bn is not None and int(math.floor(rec_bn[1])) == 17:
                bn_sx = int(math.floor(rec_bn[0]))
                tap_eff = int(rec_bn[2]) - 1 + int(round(self.cfg.eff_hog_age_latency_ticks))
            elif 17.0 <= bn_y < 18.0 and bn_dep_ms > 0:
                bn_sx = max(1, min(8, int(math.floor(ax_c))))
                est_age = max(1, int(round((1000 - min(1000, bn_dep_ms)) / 50.0)))
                tap_eff = est_age - 1 + int(round(self.cfg.eff_hog_age_latency_ticks))
            if bn_sx is not None and tap_eff is not None and (1 <= bn_sx <= 8):
                entry = self._bandit_stand.get(f'{bn_sx},{tap_eff}')
                if entry is None and 18 < tap_eff <= 20:
                    entry = self._bandit_stand.get(f'{bn_sx},18')
        else:
            yb = round(float(ay_sim) * 10.0) / 10.0
            if 13.8 <= yb <= 17.6:
                (x0, x1, x2) = self._bandit_xbins
                if ax_c < x0:
                    xb_order = ('3.0', '3.3')
                elif ax_c < x1:
                    xb_order = ('3.3', '3.0', '3.8')
                elif ax_c < x2:
                    xb_order = ('3.8', '3.3', '4.2')
                else:
                    xb_order = ('4.2', '3.8')
                for xb_k in xb_order:
                    entry = self._bandit_walk.get(f'{xb_k},{yb:.1f}')
                    if entry is not None:
                        break
        if entry is None:
            return None
        tw = entry.get('tower')
        kg = entry.get('king')
        if not (isinstance(tw, (list, tuple)) and len(tw) >= 3 and isinstance(kg, (list, tuple)) and (len(kg) >= 3)):
            return None
        if prefer_king:
            return ([(int(kg[0]), int(kg[1]))], True)
        if int(tw[2]) < int(kg[2]):
            return ([(int(tw[0]), int(tw[1]))], False)
        if self.cfg.enable_bomber_bandit_king:
            return ([(int(kg[0]), int(kg[1]))], True)
        return ([], False)

    @staticmethod
    def _mirror_tile_x(x_left: int, right_lane: bool) -> int:
        return 17 - x_left if right_lane else x_left

    @staticmethod
    def _pick_legal(tmask: np.ndarray, cands: list[tuple[int, int]]) -> int | None:
        for (cx, cy) in cands:
            if 0 <= cx < COLS and 0 <= cy < ROWS:
                t = cy * COLS + cx
                if bool(tmask[t]):
                    return t
        return None

    @staticmethod
    def _recent_enemy_play(obs: np.ndarray, card_vid: int, right_lane: bool, max_age_ticks: int=300) -> tuple[float, float, int] | None:
        if card_vid < 0:
            return None
        cnt = min(int(obs[H_ENEMY_PLAY_COUNT]), ENEMY_PLAY_ROWS)
        best_age = max_age_ticks + 1
        best: tuple[float, float, int] | None = None
        for i in range(cnt):
            b = H_ENEMY_PLAYS + i * ENEMY_PLAY_INTS
            if int(obs[b]) != card_vid:
                continue
            age = int(obs[b + 3])
            if age < 0 or age >= best_age:
                continue
            px = int(obs[b + 4]) / 1000.0
            py = int(obs[b + 5]) / 1000.0
            if py < 16.0 or (px >= 9.0) != right_lane:
                continue
            best_age = age
            xc = 18.0 - px if right_lane else px
            best = (xc, py, age)
        return best

    def _lookup_bomber_sb(self, is_evo: bool, sx_int: int, sb_y: float) -> tuple[str, list[tuple[int, int]]]:
        if is_evo and self.cfg.universal_4side_evo_sb:
            table = _BOMBER_EVO_UNIVERSAL_TABLE
            tol = 0.1
        else:
            table = _BOMBER_EVO_TABLE if is_evo else _BOMBER_PLAIN_TABLE
            tol = 0.15
        sx = max(0, min(8, sx_int))
        windows = table[sx]
        if not windows:
            return ('skip', [])
        max_y = max((w[1] for w in windows))
        min_y = min((w[0] for w in windows))
        for (y_lo, y_hi, cands) in windows:
            eff_tol = 0.0 if y_hi - y_lo >= 0.35 else tol
            if y_lo - eff_tol <= sb_y <= y_hi + eff_tol:
                return ('place', cands)
            if is_evo and self.cfg.universal_4side_evo_sb and (sb_y > y_hi) and (sb_y - 0.445 < y_lo) and (not any((w[1] < y_lo and w[1] - w[0] >= 0.45 for w in windows))):
                return ('place', cands)
        if sb_y > min_y + tol:
            upcoming = [w for w in windows if w[1] < sb_y]
            if upcoming or sb_y > max_y + tol:
                return ('hold', [])
        if not (is_evo and self.cfg.universal_4side_evo_sb) and sb_y >= 8.4:
            return ('place', windows[-1][2])
        return ('skip', [])

    def _lookup_mp_hogs_band(self, is_evo: bool, sx_int: int, sy_int: int, age_ticks: int, any_deploying: bool, ch_x_left: int | None=None, ch_y: int | None=None, is_initiate: bool=False) -> list[tuple[int, int]] | None:
        band = max(0, (int(age_ticks) - 1) // 5)
        sx_clamped = max(2, min(7, sx_int))

        def _filter_inlane(cands: list[tuple[int, int]]) -> list[tuple[int, int]]:
            seen: set[tuple[int, int]] = set()
            res: list[tuple[int, int]] = []
            for (lx, ly) in cands:
                if 0 <= lx <= 8 and ly >= 4 and ((lx, ly) not in seen):
                    seen.add((lx, ly))
                    res.append((lx, ly))
            return res
        if self.cfg.universal_4side_hogs:
            t_age = int(age_ticks)
            if 16 <= sy_int <= 18:
                if not is_evo:
                    if sx_int in (2, 4) and 1 <= t_age <= 24:
                        return _filter_inlane([(2, 10), (3, 9)])
                    if sx_int == 3:
                        if 15 <= t_age <= 23:
                            return _filter_inlane([(3, 11), (3, 10)])
                        if not is_initiate:
                            if 1 <= t_age <= 7:
                                return _filter_inlane([(3, 13), (3, 12)])
                            if 8 <= t_age <= 14:
                                return _filter_inlane([(3, 12), (3, 11)])
                            if t_age == 24:
                                return _filter_inlane([(3, 10), (3, 11)])
                elif 2 <= sx_int <= 4 and 38 <= t_age <= 44:
                    return _filter_inlane([(3, 8), (4, 8)])
            return None
        if self._hog_bands_ext:
            bands_list = self._hog_bands_ext.get((is_evo, sx_clamped, sy_int))
            if bands_list and band < len(bands_list):
                primary = _filter_inlane(bands_list[band])
                if primary:
                    if ch_x_left is not None and ch_y is not None and ((ch_x_left, ch_y) in primary):
                        return [(ch_x_left, ch_y)]
                    if ch_x_left is not None and ch_y is not None and (len(primary) > 1):
                        primary = sorted(primary, key=lambda t: (math.hypot(t[0] - ch_x_left, t[1] - ch_y), abs(t[0] - 3), abs(t[1] - 10)))
                    fb: list[tuple[int, int]] = list(primary)
                    if band + 1 < len(bands_list) and bands_list[band + 1]:
                        fb.extend(bands_list[band + 1][:2])
                    if band > 0 and bands_list[band - 1]:
                        fb.extend(bands_list[band - 1][:2])
                    return _filter_inlane(fb)
                return None
        if sy_int > 18 and (not any_deploying):
            return None
        table = _HOG_BRIDGE_BANDS.get((is_evo, sx_clamped))
        if not table:
            return None
        idx = min(band, len(table) - 1)
        t0 = table[idx]
        raw_cands = [t0]
        if idx + 1 < len(table) and table[idx + 1] != t0:
            raw_cands.append(table[idx + 1])
        if idx > 0 and table[idx - 1] not in raw_cands:
            raw_cands.append(table[idx - 1])
        good = _filter_inlane(raw_cands)
        return good if good else None

    def _find_fireball_slot(self, obs: np.ndarray, mask: np.ndarray) -> tuple[int, np.ndarray] | None:
        for s in range(HAND_SLOTS):
            if int(obs[H_HAND_CARD + s]) == self.cid_fireball:
                tm = mask[1 + s * TILES:1 + (s + 1) * TILES]
                if bool(tm.any()):
                    return (s, tm)
        return None

    def _compute_solo_aq_fireball_tile(self, aq_x: float, aq_y_sim: float, aq_st: int, is_evo_aq: bool, is_cloaked: bool, is_casting: bool, right_lane: bool, tmask: np.ndarray) -> int | None:
        aq_xc = 18.0 - aq_x if right_lane else aq_x
        col_left = 4 if is_evo_aq and aq_xc >= 4.1 else 3
        cand_x = self._mirror_tile_x(col_left, right_lane)
        if is_casting or is_cloaked:
            if aq_y_sim > 16.5:
                return None
            lead_y = (-1.2 if is_evo_aq else -1.8) if is_casting else -2.0 if is_evo_aq else -2.8
            ty_f = max(6.5, aq_y_sim + lead_y)
        elif is_evo_aq:
            if aq_st == ST_ATTACKING:
                ty_f = max(6.5, min(12.5, aq_y_sim - 1.0))
            elif aq_y_sim <= 14.15:
                ty_f = 12.5 if aq_y_sim >= 12.8 else max(6.5, aq_y_sim - 1.1)
            else:
                return None
        elif aq_st == ST_ATTACKING:
            ty_f = max(6.5, aq_y_sim - 2.0)
        elif 15.33 <= aq_y_sim <= 15.5:
            ty_f = 12.5
        elif 14.86 <= aq_y_sim < 15.33:
            ty_f = 11.5
        elif aq_y_sim < 14.86:
            ty_f = 11.5 if aq_y_sim >= 14.2 else 10.5
        else:
            return None
        cand_y = max(6, min(ROWS - 1, int(math.floor(ty_f))))
        cands = [(cand_x, cand_y), (cand_x, max(6, cand_y - 1)), (cand_x, min(ROWS - 1, cand_y + 1))]
        return self._pick_legal(tmask, cands)

    def _find_card_slot(self, obs: np.ndarray, mask: np.ndarray, target_cid: int) -> tuple[int, np.ndarray] | None:
        if target_cid < 0:
            return None
        for sl in range(HAND_SLOTS):
            if int(obs[H_HAND_CARD + sl]) == target_cid:
                tm = mask[1 + sl * TILES:1 + (sl + 1) * TILES]
                if bool(tm.any()):
                    return (sl, tm)
        return None

    def _try_initiate_from_wait(self, obs: np.ndarray, mask: np.ndarray, enemies: list[tuple[int, int, float, float, int, int, int, int, int]], own_units: list[tuple[int, int, float, float, int, int, int, int]], own_l_hp: int, own_r_hp: int, stats: MicroRefinerV2Stats | None) -> int:
        if self.cfg.enable_mp_hogs and self.cfg.initiate_mp_hogs:
            mp_info = self._find_card_slot(obs, mask, self.cid_mp)
            if mp_info is not None:
                (mp_sl, mp_tm) = mp_info
                all_hogs = [e for e in enemies if e[0] in self.row_rhogs_all and 7.5 <= e[3] <= 18.5]
                for right_lane in (False, True):
                    if (own_r_hp if right_lane else own_l_hp) <= 0:
                        continue
                    lane_hogs = [e for e in all_hogs if (e[2] >= 9.0) == right_lane]
                    if len(lane_hogs) < 3:
                        continue
                    lead_y = min((e[3] for e in lane_hogs))
                    if not 10.0 <= lead_y <= 18.2:
                        continue
                    if self.cfg.enable_solo_lane_filter:
                        any_dmg = any((e[4] > 0 and e[5] > 0 and (float(e[4]) / float(e[5]) < 0.9) for e in lane_hogs))
                        other_e = any((e[0] not in self.row_rhogs_all and e[1] == KIND_CHARACTER and ((e[2] >= 9.0) == right_lane) and (e[3] <= 20.5) for e in enemies))
                        own_e = any((u[1] == KIND_CHARACTER and (u[2] >= 9.0) == right_lane and (1.5 <= u[3] <= 17.0) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if any_dmg or other_e or own_e:
                            continue
                    is_evo_hogs = any((e[0] in self.row_rhogs_evo_fly or e[0] in self.row_rhogs_evo_gnd or bool(e[7] & F_FLYING) for e in lane_hogs))
                    any_dep = any((e[6] == ST_DEPLOYING or e[8] > 0 for e in lane_hogs))
                    rec = self._recent_enemy_play(obs, self.cid_rhogs_card, right_lane, max_age_ticks=300)
                    if rec is None:
                        if not any_dep:
                            continue
                        xs_c = [18.0 - e[2] if right_lane else e[2] for e in lane_hogs]
                        sx_int = int(math.floor(sum(xs_c) / len(xs_c)))
                        sy_int = 17
                        min_dep = min((e[8] for e in lane_hogs if e[8] > 0)) if any((e[8] > 0 for e in lane_hogs)) else 500
                        age_ticks = max(1, int(round((1000 - min(1000, min_dep)) / 50.0)))
                    else:
                        (sx_f, sy_f, age_ticks) = rec
                        (sx_int, sy_int) = (int(math.floor(sx_f)), int(math.floor(sy_f)))
                    eff_age = age_ticks + int(round(self.cfg.eff_hog_age_latency_ticks))
                    pref_left = self._lookup_mp_hogs_band(is_evo_hogs, sx_int, sy_int, eff_age, any_dep, is_initiate=True)
                    if pref_left:
                        cands = [(self._mirror_tile_x(lx, right_lane), ly) for (lx, ly) in pref_left]
                        best_t = self._pick_legal(mp_tm, cands)
                        if best_t is not None:
                            if stats is not None:
                                stats.mp_hogs_initiates += 1
                            return 1 + mp_sl * TILES + best_t
        if self.cfg.enable_bomber_sb and self.cfg.initiate_bomber_sb:
            bm_info = self._find_card_slot(obs, mask, self.cid_bomber)
            if bm_info is not None:
                (bm_sl, bm_tm) = bm_info
                for right_lane in (False, True):
                    if (own_r_hp if right_lane else own_l_hp) <= 0:
                        continue
                    lane_sbs = [e for e in enemies if e[0] in self.row_sb_all and (e[2] >= 9.0) == right_lane and (7.5 <= e[3] <= 18.8)]
                    if not lane_sbs:
                        continue
                    if self.cfg.enable_solo_lane_filter:
                        other_e = any((e[0] not in self.row_sb_all and e[1] == KIND_CHARACTER and ((e[2] >= 9.0) == right_lane) and (e[3] <= 18.5) for e in enemies))
                        own_e = any((u[1] == KIND_CHARACTER and (u[2] >= 9.0) == right_lane and (1.5 <= u[3] <= 16.5) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if other_e or own_e:
                            continue
                    sb = min(lane_sbs, key=lambda e: e[3])
                    is_evo_sb = sb[0] in self.row_sb_evo
                    sb_xc = 18.0 - sb[2] if right_lane else sb[2]
                    sb_y = sb[3]
                    rec = self._recent_enemy_play(obs, self.cid_sb_card, right_lane, max_age_ticks=220)
                    if rec is not None:
                        sx_est = rec[0]
                    else:
                        t_frac = max(0.1, (sb_y - 6.5) / 11.0)
                        sx_est = max(0.0, min(8.5, 3.5 + (sb_xc - 3.5) / t_frac))
                    sx_int = max(0, min(8, int(math.floor(sx_est))))
                    sb_y_eff = sb_y - self.cfg.eff_y_latency_ticks * 0.088
                    (mode, pref_left) = self._lookup_bomber_sb(is_evo_sb, sx_int, sb_y_eff)
                    if mode == 'place' and pref_left:
                        cands = [(self._mirror_tile_x(lx, right_lane), ly) for (lx, ly) in pref_left]
                        best_t = self._pick_legal(bm_tm, cands)
                        if best_t is not None:
                            if stats is not None:
                                stats.bomber_sb_initiates += 1
                            return 1 + bm_sl * TILES + best_t
        if self.cfg.enable_fb_aq and self.cfg.initiate_fb_aq:
            fb_info = self._find_card_slot(obs, mask, self.cid_fireball)
            if fb_info is not None:
                (fb_sl, fb_tm) = fb_info
                for right_lane in (False, True):
                    if (own_r_hp if right_lane else own_l_hp) <= 0:
                        continue
                    lane_aqs = [e for e in enemies if e[0] in self.row_aq_all and (e[2] >= 9.0) == right_lane and (12.5 <= e[3] <= 16.5) and (min(e[2], 18.0 - e[2]) <= 5.5)]
                    if not lane_aqs:
                        continue
                    aq = min(lane_aqs, key=lambda e: e[3])
                    (aq_row, _, aq_x, aq_y, aq_hp, aq_mhp, aq_st, aq_fl, _) = aq
                    is_evo_aq = aq_row in self.row_aq_evo
                    is_cloaked = bool(aq_fl & F_CLOAKED)
                    is_casting = aq_st == ST_CASTING
                    eff_hp_frac = 1.0 if aq_hp < 0 or aq_mhp <= 0 else float(aq_hp) / float(aq_mhp)
                    if self.cfg.enable_solo_lane_filter:
                        other_e = any((e is not aq and (not (is_evo_aq and e[0] in self.row_aq_ranger)) and (e[1] == KIND_CHARACTER) and ((e[2] >= 9.0) == right_lane) and (e[3] < aq_y + 2.5) and (math.hypot(e[2] - aq_x, e[3] - aq_y) <= 5.5) for e in enemies))
                        own_e = any((u[1] == KIND_CHARACTER and (math.hypot(u[2] - aq_x, u[3] - aq_y) <= 7.0 or ((u[2] >= 9.0) == right_lane and 1.5 <= u[3] <= aq_y + 1.5)) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if other_e or own_e:
                            continue
                    aq_y_sim = aq_y - self.cfg.eff_y_latency_ticks * 0.0604
                    min_init_hp = 0.25 if is_cloaked or is_casting else 0.35
                    if eff_hp_frac < min_init_hp:
                        continue
                    in_window = (is_casting or is_cloaked) and aq_y_sim <= 16.5 or (is_evo_aq and (aq_y_sim <= 14.05 or aq_st == ST_ATTACKING)) or (not is_evo_aq and (15.35 <= aq_y_sim <= 15.5 or 14.86 <= aq_y_sim <= 15.27 or aq_st == ST_ATTACKING))
                    if not in_window:
                        continue
                    best_t = self._compute_solo_aq_fireball_tile(aq_x, aq_y_sim, aq_st, is_evo_aq, is_cloaked, is_casting, right_lane, fb_tm)
                    if best_t is not None:
                        if stats is not None:
                            stats.fb_aq_initiates += 1
                        return 1 + fb_sl * TILES + best_t
        if self.cfg.enable_bomber_bandit and self.cfg.initiate_bomber_bandit and self.row_bandit:
            bm_info = self._find_card_slot(obs, mask, self.cid_bomber)
            if bm_info is not None:
                (bm_sl, bm_tm) = bm_info
                for right_lane in (False, True):
                    if (own_r_hp if right_lane else own_l_hp) <= 0:
                        continue
                    lane_bns = [e for e in enemies if e[0] in self.row_bandit and (e[2] >= 9.0) == right_lane and (14.8 <= e[3] <= 17.6) and (e[6] in (ST_MOVING, ST_DEPLOYING)) and (e[4] < 0 or e[5] <= 0 or float(e[4]) / float(e[5]) >= 0.85)]
                    if len(lane_bns) != 1:
                        continue
                    bn = lane_bns[0]
                    (bn_x, bn_y) = (bn[2], bn[3])
                    if self.cfg.enable_solo_lane_filter:
                        other_e = any((e is not bn and e[1] == KIND_CHARACTER and ((e[2] >= 9.0) == right_lane and e[3] <= 19.5 or math.hypot(e[2] - bn_x, e[3] - bn_y) <= 5.5) for e in enemies))
                        own_e = any((u[1] == KIND_CHARACTER and (u[2] >= 9.0) == right_lane and (1.5 <= u[3] <= 17.0) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if other_e or own_e:
                            continue
                    ay_sim = bn_y - self.cfg.eff_y_latency_ticks * 0.089
                    ax_c = 18.0 - bn_x if right_lane else bn_x
                    if 15.28 <= ay_sim <= 15.74:
                        pref_left_bn = [(2, 9), (4, 9)] if ax_c < 3.5 else [(4, 9), (2, 9)]
                        cands = [(self._mirror_tile_x(lx, right_lane), ly) for (lx, ly) in pref_left_bn]
                        best_t = self._pick_legal(bm_tm, cands)
                        if best_t is not None:
                            if stats is not None:
                                stats.bomber_bandit_initiates += 1
                            return 1 + bm_sl * TILES + best_t
        return WAIT

    def refine_action(self, obs: np.ndarray, mask: np.ndarray, act: int, stats: MicroRefinerV2Stats | None=None) -> int:
        own_l_hp = int(obs[H_TOWERS + 2])
        own_l_mhp = int(obs[H_TOWERS + 3])
        own_r_hp = int(obs[H_TOWERS + 4])
        own_r_mhp = int(obs[H_TOWERS + 5])
        free_elx = (int(obs[H_ELIXIR]) - int(obs[H_ELIXIR_RESERVED])) / ELIXIR_SCALE
        cur_tick = int(obs[H_TICK])
        if self._pending_aq_fb is None:
            if act == WAIT:
                if not self.cfg.any_initiate:
                    return act
            elif not 1 <= act < FIRST_ABILITY:
                return act
            else:
                (slot_chk, _) = divmod(act - 1, TILES)
                if not 0 <= slot_chk < HAND_SLOTS:
                    return act
                if int(obs[H_HAND_CARD + slot_chk]) not in (self.cid_mp, self.cid_bomber, self.cid_fireball):
                    return act
        n_ent = min(int(obs[H_ENTITY_COUNT]), MAX_ENTITIES)
        enemies: list[tuple[int, int, float, float, int, int, int, int, int]] = []
        own_units: list[tuple[int, int, float, float, int, int, int, int]] = []
        for i in range(n_ent):
            b = HEADER_INTS + i * ENTITY_INTS
            fl = int(obs[b + E_FLAGS])
            hp = int(obs[b + E_HP])
            if not fl & F_ALIVE or hp == 0:
                continue
            row = int(obs[b + E_ROW])
            if row < 0:
                continue
            side = int(obs[b + E_SIDE])
            kind = int(obs[b + E_KIND])
            xt = int(obs[b + E_X]) / 1000.0
            yt = int(obs[b + E_Y]) / 1000.0
            mhp = int(obs[b + E_MAX_HP])
            st = int(obs[b + E_STATE])
            if side == 1:
                dep_ms = int(obs[b + E_DEPLOY_MS])
                enemies.append((row, kind, xt, yt, hp, mhp, st, fl, dep_ms))
            elif side == 0:
                own_units.append((row, kind, xt, yt, hp, mhp, st, fl))
        if self.cfg.enable_stateful_aq_hold and self._pending_aq_fb is not None:
            p = self._pending_aq_fb
            p_right = bool(p['right_lane'])
            fb_info = self._find_fireball_slot(obs, mask)
            if cur_tick - int(p['start_tick']) > 60 or fb_info is None or (own_r_hp if p_right else own_l_hp) <= 0:
                self._pending_aq_fb = None
            else:
                (fb_slot, fb_tmask) = fb_info
                lane_aqs = [e for e in enemies if e[0] in self.row_aq_all and (e[2] >= 9.0) == p_right and (11.5 <= e[3] <= 18.0) and (min(e[2], 18.0 - e[2]) <= 5.5)]
                if not lane_aqs:
                    self._pending_aq_fb = None
                else:
                    aq = min(lane_aqs, key=lambda e: e[3])
                    (aq_row, _, aq_x, aq_y, aq_hp, aq_mhp, aq_st, aq_fl, _) = aq
                    is_evo_aq = aq_row in self.row_aq_evo
                    is_cloaked = bool(aq_fl & F_CLOAKED)
                    is_casting = aq_st == ST_CASTING
                    eff_hp_frac = 1.0 if aq_hp < 0 or aq_mhp <= 0 else float(aq_hp) / float(aq_mhp)
                    other_e = any((e is not aq and e[1] == KIND_CHARACTER and ((e[2] >= 9.0) == p_right) and (e[3] < aq_y + 2.5) and (math.hypot(e[2] - aq_x, e[3] - aq_y) <= 5.5) for e in enemies))
                    own_e = any((u[1] == KIND_CHARACTER and (math.hypot(u[2] - aq_x, u[3] - aq_y) <= 7.0 or ((u[2] >= 9.0) == p_right and 1.5 <= u[3] <= aq_y + 1.5)) for u in own_units))
                    if other_e or own_e or self._has_own_pending_in_lane(obs, p_right):
                        self._pending_aq_fb = None
                    else:
                        dy_aq = self.cfg.eff_y_latency_ticks * 0.0604
                        aq_y_sim = aq_y - dy_aq
                        ready_fire = (is_casting or is_cloaked) and aq_y_sim <= 16.5 or (is_evo_aq and (aq_y_sim <= 14.05 or eff_hp_frac < 0.99 or aq_st == ST_ATTACKING)) or (not is_evo_aq and (15.38 <= aq_y_sim <= 15.5 or aq_y_sim <= 15.27 or aq_st == ST_ATTACKING)) or (free_elx >= 9.3)
                        if ready_fire:
                            self._pending_aq_fb = None
                            best_t = self._compute_solo_aq_fireball_tile(aq_x, aq_y_sim, aq_st, is_evo_aq, is_cloaked, is_casting, p_right, fb_tmask)
                            if best_t is not None:
                                if stats is not None:
                                    stats.fb_aq_overrides += 1
                                    if is_casting or is_cloaked:
                                        stats.fb_aq_reactive_cloak_overrides += 1
                                return 1 + fb_slot * TILES + best_t
                        else:
                            swallow = act == WAIT
                            if 1 <= act < FIRST_ABILITY:
                                (a_slot, a_tile) = divmod(act - 1, TILES)
                                if a_slot == fb_slot:
                                    (ay_t, ax_t) = divmod(a_tile, COLS)
                                    if math.hypot(ax_t + 0.5 - aq_x, ay_t + 0.5 - aq_y) <= 3.5:
                                        swallow = True
                            if swallow:
                                if stats is not None:
                                    stats.fb_aq_holds += 1
                                return WAIT
                            self._pending_aq_fb = None
        if act == WAIT and self.cfg.any_initiate and enemies:
            init_act = self._try_initiate_from_wait(obs, mask, enemies, own_units, own_l_hp, own_r_hp, stats)
            if init_act != WAIT:
                return init_act
        if not 1 <= act < FIRST_ABILITY:
            return act
        (slot, chosen_tile) = divmod(act - 1, TILES)
        if not 0 <= slot < HAND_SLOTS:
            return act
        cid = int(obs[H_HAND_CARD + slot])
        if cid not in (self.cid_mp, self.cid_bomber, self.cid_fireball):
            return act
        tmask = mask[1 + slot * TILES:1 + (slot + 1) * TILES]
        (ch_y, ch_x) = divmod(chosen_tile, COLS)
        (ch_xf, ch_yf) = (ch_x + 0.5, ch_y + 0.5)
        if not enemies:
            return act
        if cid == self.cid_mp and self.cfg.enable_mp_hogs:
            if ch_yf >= 15.5:
                return act
            right_lane = ch_xf >= 9.0
            if (own_r_hp if right_lane else own_l_hp) <= 0:
                return act
            all_hogs = [e for e in enemies if e[0] in self.row_rhogs_all and 7.5 <= e[3] <= 18.5]
            lane_hogs = [e for e in all_hogs if (e[2] >= 9.0) == right_lane]
            if len(lane_hogs) >= 3:
                lead_y = min((e[3] for e in lane_hogs))
                if 10.0 <= lead_y <= 18.2:
                    if self.cfg.enable_solo_lane_filter:
                        any_damaged_hog = any((e[4] > 0 and e[5] > 0 and (float(e[4]) / float(e[5]) < 0.9) for e in lane_hogs))
                        has_other_enemy_lane = any((e[0] not in self.row_rhogs_all and e[1] == KIND_CHARACTER and ((e[2] >= 9.0) == right_lane and e[3] <= 20.5 or math.hypot(e[2] - ch_xf, e[3] - ch_yf) <= 5.0) for e in enemies))
                        has_own_lane_unit = any((u[1] == KIND_CHARACTER and (u[2] >= 9.0) == right_lane and (1.5 <= u[3] <= 17.0) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if any_damaged_hog or has_other_enemy_lane or has_own_lane_unit:
                            if stats is not None:
                                stats.mp_hogs_skipped_cluttered += 1
                            return act
                    is_evo_hogs = any((e[0] in self.row_rhogs_evo_fly or e[0] in self.row_rhogs_evo_gnd or bool(e[7] & F_FLYING) for e in lane_hogs))
                    any_deploying = any((e[6] == ST_DEPLOYING or e[8] > 0 for e in lane_hogs))
                    rec = self._recent_enemy_play(obs, self.cid_rhogs_card, right_lane, max_age_ticks=300)
                    if rec is None:
                        if not any_deploying:
                            if stats is not None:
                                stats.mp_hogs_skipped_walkin += 1
                            return act
                        xs_c = [18.0 - e[2] if right_lane else e[2] for e in lane_hogs]
                        sx_int = int(math.floor(sum(xs_c) / len(xs_c)))
                        sy_int = 17
                        min_dep = min((e[8] for e in lane_hogs if e[8] > 0)) if any((e[8] > 0 for e in lane_hogs)) else 500
                        age_ticks = max(1, int(round((1000 - min(1000, min_dep)) / 50.0)))
                    else:
                        (sx_f, sy_f, age_ticks) = rec
                        sx_int = int(math.floor(sx_f))
                        sy_int = int(math.floor(sy_f))
                    eff_age_ticks = age_ticks + int(round(self.cfg.eff_hog_age_latency_ticks))
                    ch_x_left = 17 - ch_x if right_lane else ch_x
                    pref_left = self._lookup_mp_hogs_band(is_evo_hogs, sx_int, sy_int, eff_age_ticks, any_deploying, ch_x_left=ch_x_left, ch_y=ch_y)
                    if pref_left is None:
                        if stats is not None:
                            stats.mp_hogs_skipped_walkin += 1
                        return act
                    cands = [(self._mirror_tile_x(lx, right_lane), ly) for (lx, ly) in pref_left]
                    best_t = self._pick_legal(tmask, cands)
                    if best_t is not None and best_t != chosen_tile:
                        if stats is not None:
                            if is_evo_hogs:
                                stats.mp_hogs_evo_overrides += 1
                            else:
                                stats.mp_hogs_std_overrides += 1
                        return 1 + slot * TILES + best_t
            return act
        if cid == self.cid_bomber and (self.cfg.enable_bomber_sb or self.cfg.enable_bomber_bandit):
            if ch_yf >= 15.5:
                return act
            right_lane = ch_xf >= 9.0
            if (own_r_hp if right_lane else own_l_hp) <= 0:
                return act
            if self.cfg.enable_bomber_sb:
                lane_sbs = [e for e in enemies if e[0] in self.row_sb_all and (e[2] >= 9.0) == right_lane and (7.5 <= e[3] <= 18.8)]
                if lane_sbs:
                    if self.cfg.enable_solo_lane_filter:
                        has_other_enemy = any((e[0] not in self.row_sb_all and e[1] == KIND_CHARACTER and (math.hypot(e[2] - ch_xf, e[3] - ch_yf) <= 7.5 or ((e[2] >= 9.0) == right_lane and e[3] <= 18.5)) for e in enemies))
                        has_own_lane = any((u[1] == KIND_CHARACTER and (u[2] >= 9.0) == right_lane and (1.5 <= u[3] <= 16.5) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if has_other_enemy or has_own_lane:
                            if stats is not None:
                                stats.bomber_sb_skipped_cluttered += 1
                            return act
                    sb = min(lane_sbs, key=lambda e: e[3])
                    is_evo_sb = sb[0] in self.row_sb_evo
                    sb_xc = 18.0 - sb[2] if right_lane else sb[2]
                    sb_y = sb[3]
                    rec = self._recent_enemy_play(obs, self.cid_sb_card, right_lane, max_age_ticks=220)
                    if rec is not None:
                        sx_est = rec[0]
                    else:
                        t_frac = max(0.1, (sb_y - 6.5) / 11.0)
                        sx_est = max(0.0, min(8.5, 3.5 + (sb_xc - 3.5) / t_frac))
                    sx_int = max(0, min(8, int(math.floor(sx_est))))
                    sb_y_eff = sb_y - self.cfg.eff_y_latency_ticks * 0.088
                    (mode, pref_left) = self._lookup_bomber_sb(is_evo_sb, sx_int, sb_y_eff)
                    if mode == 'hold':
                        if self.cfg.enable_sb_timing_hold and free_elx < 9.2:
                            if stats is not None:
                                stats.bomber_sb_holds += 1
                            return WAIT
                        return act
                    if mode == 'place' and pref_left:
                        cands = [(self._mirror_tile_x(lx, right_lane), ly) for (lx, ly) in pref_left]
                        best_t = self._pick_legal(tmask, cands)
                        if best_t is not None and best_t != chosen_tile:
                            if stats is not None:
                                if is_evo_sb:
                                    stats.bomber_sb_evo_overrides += 1
                                else:
                                    stats.bomber_sb_std_overrides += 1
                            return 1 + slot * TILES + best_t
                    return act
            if self.cfg.enable_bomber_bandit and self.row_bandit:
                lane_bandits = [e for e in enemies if e[0] in self.row_bandit and (e[2] >= 9.0) == right_lane and (13.75 <= e[3] <= 17.85) and (e[6] in (ST_MOVING, ST_DEPLOYING)) and (e[4] < 0 or e[5] <= 0 or float(e[4]) / float(e[5]) >= 0.85)]
                if len(lane_bandits) == 1:
                    bn = lane_bandits[0]
                    (bn_x, bn_y, bn_st, bn_dep_ms) = (bn[2], bn[3], bn[6], bn[8])
                    if self.cfg.enable_solo_lane_filter:
                        has_other_enemy = any((e is not bn and e[1] == KIND_CHARACTER and ((e[2] >= 9.0) == right_lane and e[3] <= 19.5 or math.hypot(e[2] - bn_x, e[3] - bn_y) <= 5.5 or math.hypot(e[2] - ch_xf, e[3] - ch_yf) <= 5.0) for e in enemies))
                        has_own_lane = any((u[1] == KIND_CHARACTER and (u[2] >= 9.0) == right_lane and (1.5 <= u[3] <= 17.0) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                        if has_other_enemy or has_own_lane:
                            if stats is not None:
                                stats.bomber_bandit_skipped_cluttered += 1
                            return act
                    pref_left_bn: list[tuple[int, int]] = []
                    used_king_spot = False
                    en_elx = float(max(0, int(obs[H_ENEMY_ELIXIR]))) / float(ELIXIR_SCALE)
                    prefer_king = bool(self.cfg.enable_bomber_bandit_king and en_elx >= float(self.cfg.bandit_king_enemy_elixir))
                    rec_bn = self._recent_enemy_play(obs, self.cid_bandit_card, right_lane, max_age_ticks=110)
                    ay_sim = bn_y - self.cfg.eff_y_latency_ticks * 0.089
                    ax_c = 18.0 - bn_x if right_lane else bn_x
                    is_bn_deploying = bn_st == ST_DEPLOYING or bn_dep_ms > 0
                    tbl_hit = self._lookup_bandit_table(ax_c, bn_y, ay_sim, is_bn_deploying, bn_dep_ms, rec_bn, prefer_king)
                    if tbl_hit is not None:
                        (pref_left_bn, used_king_spot) = tbl_hit
                    elif not self._bandit_walk and (not self._bandit_stand):
                        matched_bridge = False
                        if rec_bn is not None:
                            bn_sx = int(math.floor(rec_bn[0]))
                            bn_sy = int(math.floor(rec_bn[1]))
                            if bn_sy == 17 and bn_sx in _BANDIT_BRIDGE_TABLE:
                                matched_bridge = True
                                tap_eff = int(rec_bn[2]) - 1 + int(round(self.cfg.eff_hog_age_latency_ticks))
                                ((z_lo, z_hi, z_tiles), (k_lo, k_hi, k_tiles), hi_king_wins) = _BANDIT_BRIDGE_TABLE[bn_sx]
                                if prefer_king:
                                    for (hk_lo, hk_hi, hk_tiles) in hi_king_wins:
                                        if hk_lo <= tap_eff <= hk_hi:
                                            pref_left_bn = list(hk_tiles)
                                            used_king_spot = True
                                            break
                                    if not pref_left_bn and z_lo <= tap_eff <= z_hi:
                                        pref_left_bn = list(z_tiles)
                                elif z_lo <= tap_eff <= z_hi:
                                    pref_left_bn = list(z_tiles)
                                elif self.cfg.enable_bomber_bandit_king and k_lo <= tap_eff <= k_hi:
                                    pref_left_bn = list(k_tiles)
                                    used_king_spot = True
                        if not matched_bridge:
                            if prefer_king:
                                if ax_c >= 3.5 and 15.05 <= ay_sim <= 15.74:
                                    pref_left_bn = [(8, 8), (7, 8)] if ay_sim < 15.4 else [(7, 8), (8, 8)]
                                    used_king_spot = True
                                elif ax_c < 3.5 and 15.05 <= ay_sim <= 15.32:
                                    pref_left_bn = [(7, 8)]
                                    used_king_spot = True
                                elif 15.28 <= ay_sim <= 15.74:
                                    pref_left_bn = [(2, 9), (4, 9)] if ax_c < 3.7 else [(4, 9), (2, 9)]
                            elif 15.28 <= ay_sim <= 15.74:
                                pref_left_bn = [(2, 9), (4, 9)] if ax_c < 3.7 else [(4, 9), (2, 9)]
                            elif self.cfg.enable_bomber_bandit_king and 15.05 <= ay_sim < 15.28:
                                pref_left_bn = [(7, 8), (8, 8)] if ax_c < 3.7 else [(8, 8), (7, 8)]
                                used_king_spot = True
                            elif self.cfg.enable_bomber_bandit_early and 16.05 <= ay_sim <= 17.45:
                                pref_left_bn = [(7, 14), (7, 13)]
                    if pref_left_bn:
                        cands = [(self._mirror_tile_x(lx, right_lane), ly) for (lx, ly) in pref_left_bn]
                        best_t = self._pick_legal(tmask, cands)
                        if best_t is not None and best_t != chosen_tile:
                            if stats is not None:
                                if used_king_spot:
                                    stats.bomber_bandit_king_overrides += 1
                                else:
                                    stats.bomber_bandit_overrides += 1
                            return 1 + slot * TILES + best_t
            return act
        if cid == self.cid_fireball and self.cfg.enable_fb_aq:
            aqs = [e for e in enemies if e[0] in self.row_aq_all and 12.5 <= e[3] <= 17.5 and (min(e[2], 18.0 - e[2]) <= 5.5) and (math.hypot(e[2] - ch_xf, e[3] - ch_yf) <= 3.5)]
            if not aqs:
                return act
            aq = min(aqs, key=lambda e: math.hypot(e[2] - ch_xf, e[3] - ch_yf))
            (aq_row, _, aq_x, aq_y, aq_hp, aq_mhp, aq_st, aq_fl, _) = aq
            is_evo_aq = aq_row in self.row_aq_evo
            is_cloaked = bool(aq_fl & F_CLOAKED)
            is_casting = aq_st == ST_CASTING
            eff_hp_frac = 1.0 if aq_hp < 0 or aq_mhp <= 0 else float(aq_hp) / float(aq_mhp)
            right_lane = aq_x >= 9.0
            tw_hp = own_r_hp if right_lane else own_l_hp
            tw_mhp = own_r_mhp if right_lane else own_l_mhp
            if tw_hp <= 0:
                return act
            tower_healthy = tw_mhp <= 0 or float(tw_hp) / float(tw_mhp) >= 0.25
            if self.cfg.enable_solo_lane_filter:
                has_other_enemy = any((e is not aq and (e[1] in (KIND_CHARACTER, KIND_TOWER) and math.hypot(e[2] - ch_xf, e[3] - ch_yf) <= 3.2 or (e[1] == KIND_CHARACTER and (e[2] >= 9.0) == right_lane and (e[3] < aq_y + 2.5) and (math.hypot(e[2] - aq_x, e[3] - aq_y) <= 5.5))) for e in enemies))
                has_own_near_aq = any((u[1] == KIND_CHARACTER and (math.hypot(u[2] - aq_x, u[3] - aq_y) <= 7.0 or ((u[2] >= 9.0) == right_lane and 1.5 <= u[3] <= aq_y + 1.5)) for u in own_units)) or self._has_own_pending_in_lane(obs, right_lane)
                if has_other_enemy or has_own_near_aq:
                    if stats is not None:
                        stats.fb_aq_skipped_cluttered += 1
                    return act
            dy_aq = self.cfg.eff_y_latency_ticks * 0.0604
            aq_y_sim = aq_y - dy_aq
            if (self.cfg.enable_stateful_aq_hold or self.cfg.enable_aq_timing_hold) and free_elx < 9.3 and tower_healthy:
                want_hold = False
                if (is_cloaked or is_casting) and aq_y_sim > 16.5:
                    want_hold = True
                elif aq_st == ST_MOVING and (not is_cloaked) and (not is_casting):
                    plain_hold = not is_evo_aq and eff_hp_frac >= 0.9 and (15.5 < aq_y_sim <= 17.5 or 15.27 < aq_y_sim < 15.38)
                    evo_hold = is_evo_aq and eff_hp_frac >= 0.99 and (14.05 < aq_y_sim <= 17.5)
                    want_hold = plain_hold or evo_hold
                if want_hold:
                    if self.cfg.enable_stateful_aq_hold:
                        self._pending_aq_fb = {'right_lane': right_lane, 'is_evo': is_evo_aq, 'start_tick': cur_tick}
                    if stats is not None:
                        stats.fb_aq_holds += 1
                    return WAIT
            aq_xc = 18.0 - aq_x if right_lane else aq_x
            col_left = 4 if is_evo_aq and aq_xc >= 4.1 else 3
            cand_x = self._mirror_tile_x(col_left, right_lane)
            if is_casting or is_cloaked:
                if aq_y_sim > 16.5:
                    return act
                lead_y = (-1.2 if is_evo_aq else -1.8) if is_casting else -2.0 if is_evo_aq else -2.8
                ty_f = max(6.5, aq_y_sim + lead_y)
            elif is_evo_aq:
                if aq_st == ST_ATTACKING:
                    ty_f = max(6.5, min(12.5, aq_y_sim - 1.0))
                elif aq_y_sim <= 14.15:
                    ty_f = 12.5 if aq_y_sim >= 12.8 else max(6.5, aq_y_sim - 1.1)
                else:
                    return act
            elif aq_st == ST_ATTACKING:
                ty_f = max(6.5, aq_y_sim - 2.0)
            elif 15.33 <= aq_y_sim <= 15.5:
                ty_f = 12.5
            elif 14.86 <= aq_y_sim < 15.33:
                ty_f = 11.5
            elif aq_y_sim < 14.86:
                ty_f = 11.5 if aq_y_sim >= 14.2 else 10.5
            else:
                return act
            cand_y = max(6, min(ROWS - 1, int(math.floor(ty_f))))
            if math.hypot(ch_xf - (cand_x + 0.5), ch_yf - (cand_y + 0.5)) <= 1.05 and ch_yf < aq_y - 0.5:
                return act
            cands = [(cand_x, cand_y), (cand_x, max(6, cand_y - 1)), (cand_x, min(ROWS - 1, cand_y + 1))]
            best_t = self._pick_legal(tmask, cands)
            if best_t is not None and best_t != chosen_tile:
                if stats is not None:
                    stats.fb_aq_overrides += 1
                    if is_casting or is_cloaked:
                        stats.fb_aq_reactive_cloak_overrides += 1
                return 1 + slot * TILES + best_t
        return act
