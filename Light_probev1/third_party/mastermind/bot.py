"""Self-contained TowerBench adapter for Mastermind v1 (pure PyTorch, fair-play public state only).

Usage:
    towerbench test --bot bot:make --diagnostics
    towerbench eval --bot bot:make --budget standard --out ./tb_report
"""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import sys
from typing import Any

import numpy as np
import torch

_ROOT_DIR = Path(__file__).resolve().parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

try:
    from towerbench.bots import Bot
except ImportError:
    class Bot:  # fallback for standalone tests without towerbench installed
        needs_fields: bool = False
        hidden_reads: tuple[str, ...] = ()
        needs_oracle: bool = False
        max_batch: int | None = None

        def bind(self, vector: Any, registry: Any = None) -> None:
            self.vector = vector

        def begin(self, env: int, seat: int, game: Any) -> None:
            pass

        def end(self, env: int, seat: int) -> None:
            pass

from mastermind.encoder import ObservationLayout, SeatObservationEncoder
from mastermind.features import (
    BUFF_SLOTS,
    MAX_NUM_DIM,
    PREV_DIM,
    ROLE_MATCH,
    ROLE_TOWER,
    TILES,
    TOWERS_START,
    UNITS_START,
)
from mastermind.history import StreamingHistory
from mastermind.model import MastermindActor, MastermindConfig
from mastermind.tables import DEFAULT_TABLES_PATH, load_static_bundle_with_sha

DEFAULT_WEIGHTS = _ROOT_DIR / "weights" / "mastermind_v1.pt"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_device(device: str | None) -> torch.device:
    spec = device or os.environ.get("TOWERBENCH_TORCH_DEVICE", "auto")
    if spec == "auto":
        dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    else:
        dev = torch.device(spec)
        if dev.type == "cuda" and not torch.cuda.is_available():
            dev = torch.device("cpu")
    if dev.type == "cuda" and dev.index is None:
        dev = torch.device(f"cuda:{torch.cuda.current_device()}")
    return dev


def _supports_native_bf16(device: torch.device) -> bool:
    """Return True only on NVIDIA GPUs with native BF16 hardware (compute capability >= 8.0)."""
    if device.type != "cuda" or getattr(torch.version, "hip", None) is not None:
        return False
    try:
        major, _minor = torch.cuda.get_device_capability(device)
    except Exception:
        return False
    return int(major) >= 8


def _resolve_dtype(device: torch.device, dtype: str | None) -> torch.dtype:
    if dtype is not None and dtype not in ("auto", "fp32", "bf16"):
        raise ValueError(f"Unsupported dtype={dtype!r}; expected None, 'auto', 'fp32', or 'bf16'")
    if device.type != "cuda":
        if dtype == "bf16":
            raise ValueError("dtype='bf16' requires a CUDA GPU with native BF16 support (compute capability >= 8.0)")
        return torch.float32
    if dtype == "fp32":
        return torch.float32
    if dtype == "bf16":
        if not _supports_native_bf16(device):
            raise ValueError(
                f"dtype='bf16' requested on {device}, which lacks native BF16 support (compute capability < 8.0)"
            )
        return torch.bfloat16
    return torch.bfloat16 if _supports_native_bf16(device) else torch.float32


def _expand_obs(
    obs4: np.ndarray,
    header_ints: int,
    max_entities: int,
    src_entity_ints: int,
    kind_col: int,
    char_kind: int,
) -> np.ndarray:
    """Expand public Schema-4+ observations into Mastermind's internal entity layout with unit meters unknown (255)."""
    b = obs4.shape[0]
    out = np.zeros((b, header_ints + max_entities * 37), dtype=np.int32)
    out[:, :header_ints] = obs4[:, :header_ints]
    src_e = obs4[:, header_ints : header_ints + max_entities * src_entity_ints].reshape(
        b, max_entities, src_entity_ints
    )[:, :, :34]
    dst_e = out[:, header_ints:].reshape(b, max_entities, 37)
    dst_e[:, :, :34] = src_e
    dst_e[:, :, 34] = np.where(src_e[:, :, kind_col] == char_kind, 255, 0)
    return out


def _draw_masked(
    logits: np.ndarray,
    mask: np.ndarray | None,
    temp: float,
    top_p: float,
    rng: np.random.Generator,
) -> int:
    x = logits.astype(np.float64, copy=False)
    if mask is not None:
        if not mask.any():
            return -1
        x_masked = np.where(mask, x, -1e18)
    else:
        x_masked = x

    if temp <= 0.0:
        return int(np.argmax(x_masked))

    inv_t = 1.0 / max(float(temp), 1e-6)
    scaled = x_masked * inv_t
    if mask is not None:
        mval = float(np.max(scaled[mask]))
        probs = np.where(mask, np.exp(np.clip(scaled - mval, -60.0, 0.0)), 0.0)
    else:
        mval = float(np.max(scaled))
        probs = np.exp(np.clip(scaled - mval, -60.0, 0.0))

    total = float(probs.sum())
    if total <= 0.0 or not np.isfinite(total):
        return int(np.argmax(x_masked))
    probs = probs / total

    p = float(top_p)
    if 0.0 < p < 1.0:
        order = np.argsort(probs)[::-1]
        sorted_p = probs[order]
        csum = np.cumsum(sorted_p)
        cutoff = int(np.searchsorted(csum, p, side="left")) + 1
        cutoff = max(1, min(cutoff, len(order)))
        keep_idx = order[:cutoff]
        keep_p = sorted_p[:cutoff]
        keep_sum = float(keep_p.sum())
        if keep_sum <= 0.0 or not np.isfinite(keep_sum):
            return int(keep_idx[0])
        cdf = np.cumsum(keep_p, dtype=np.float64)
        u = float(rng.random())
        pos = min(int(np.searchsorted(cdf, max(u, 1e-12) * keep_sum, side="right")), len(keep_idx) - 1)
        idx = int(keep_idx[pos])
        if mask is not None and not mask[idx]:
            return int(np.argmax(x_masked))
        return idx

    cdf = np.cumsum(probs, dtype=np.float64)
    u = float(rng.random())
    idx = min(int(np.searchsorted(cdf, max(u, 1e-12) * float(cdf[-1]), side="right")), len(probs) - 1)
    if mask is not None and not mask[idx]:
        idx = int(np.flatnonzero(mask)[0])
    return idx


class MastermindBot(Bot):
    """GPU-batched (and CPU-compatible) fair-play TowerBench bot for Mastermind v1."""

    needs_fields: bool = False
    hidden_reads: tuple[str, ...] = ()
    needs_oracle: bool = False
    max_batch: int | None = None

    def __init__(
        self,
        checkpoint: str | Path | None = None,
        *,
        tables_path: str | Path = DEFAULT_TABLES_PATH,
        sha256: str | None = None,
        tables_sha256: str | None = None,
        gate_temp: float = 1.0,
        cand_temp: float = 0.25,
        tile_temp: float = 0.25,
        cand_top_p: float = 0.9,
        tile_top_p: float = 0.9,
        device: str | None = None,
        dtype: str | None = None,
        threads: int | None = None,
    ) -> None:
        self.ckpt_path = Path(checkpoint) if checkpoint is not None else DEFAULT_WEIGHTS
        if not self.ckpt_path.is_file():
            raise FileNotFoundError(f"Mastermind v1 weights not found at {self.ckpt_path}")
        self.weights_sha256 = _sha256_file(self.ckpt_path)
        if sha256 and self.weights_sha256 != sha256:
            raise ValueError(f"Checkpoint sha256 {self.weights_sha256} != expected {sha256}")

        self.tables_path = Path(tables_path)
        if not self.tables_path.is_file():
            raise FileNotFoundError(f"Mastermind v1 static tables not found at {self.tables_path}")
        self.bundle, self.tables_sha256 = load_static_bundle_with_sha(self.tables_path)
        if tables_sha256 and self.tables_sha256 != tables_sha256:
            raise ValueError(f"Tables sha256 {self.tables_sha256} != expected {tables_sha256}")

        for name, val in (("gate_temp", gate_temp), ("cand_temp", cand_temp), ("tile_temp", tile_temp)):
            fv = float(val)
            if not math.isfinite(fv) or fv < 0.0:
                raise ValueError(f"{name} must be finite and >= 0.0, got {val!r}")
        for name, val in (("cand_top_p", cand_top_p), ("tile_top_p", tile_top_p)):
            fv = float(val)
            if not math.isfinite(fv) or not (0.0 < fv <= 1.0):
                raise ValueError(f"{name} must be finite and in (0.0, 1.0], got {val!r}")

        self.gate_temp = float(gate_temp)
        self.cand_temp = float(cand_temp)
        self.tile_temp = float(tile_temp)
        self.cand_top_p = float(cand_top_p)
        self.tile_top_p = float(tile_top_p)

        self.device = _resolve_device(device)
        self.dtype = _resolve_dtype(self.device, dtype)
        if self.device.type == "cpu" and threads is not None:
            torch.set_num_threads(max(1, int(threads)))

        payload = torch.load(self.ckpt_path, map_location="cpu", weights_only=True)
        cfg = MastermindConfig.from_dict(payload["config"])
        with torch.random.fork_rng(devices=[]):
            self.policy = MastermindActor(cfg).to(device=self.device, dtype=torch.float32).eval()
        self.policy.load_state_dict(payload["state_dict"], strict=True)
        for p in self.policy.parameters():
            p.requires_grad_(False)

        self.vector: Any = None
        self.obs_layout: ObservationLayout | None = None
        self.target_schema: Any = None
        self.enc: SeatObservationEncoder | None = None
        self.hist: StreamingHistory | None = None
        self.mirror_id: int = -1
        self.hand_card_cols: np.ndarray | None = None
        self.ab_cmd_ticks_cols: np.ndarray | None = None
        self.ab_unit_cols: np.ndarray | None = None
        self.pending_count_col: int = -1
        self.tick_col: int = -1
        self.ent_cnt_col: int = -1
        self.step_count: np.ndarray | None = None
        self.rngs: dict[int, np.random.Generator] = {}
        self.ene_ab_state: dict[int, list[int]] = {}
        self.ene_ab_prev: dict[int, dict[int, int]] = {}
        self.ene_ab_last_cast: dict[int, dict[int, int]] = {}
        self.last_ab_submit: dict[tuple[int, int], tuple[int, int]] = {}

    def _warmup_kernels(self) -> None:
        """Warm up both the temporal step and 2D conv tile head so first play never stalls."""
        assert self.hist is not None
        n_tok = 48
        dummy_enc = {
            "role": np.zeros((1, n_tok), dtype=np.uint8),
            "identity": np.zeros((1, n_tok), dtype=np.int16),
            "buff_ids": np.zeros((1, n_tok, BUFF_SLOTS), dtype=np.int16),
            "nums": np.zeros((1, n_tok, MAX_NUM_DIM), dtype=np.float32),
            "prev": np.zeros((1, PREV_DIM), dtype=np.float32),
            "ability_card": np.zeros((1, 2), dtype=np.int16),
            "legal_cand": np.ones((1, 6), dtype=np.bool_),
            "ability_unit_slot": np.full((1, 2), -1, dtype=np.int16),
        }
        dummy_enc["role"][0, 0] = ROLE_MATCH
        dummy_enc["role"][0, TOWERS_START:UNITS_START] = ROLE_TOWER
        ctx = self.hist.step(dummy_enc, np.array([0], dtype=np.int64))
        _ = self.hist.tile_logits(
            ctx["d"],
            ctx["cands"][:, 0],
            ctx["board"],
            ctx["h_short"],
            ctx["sp_xy"],
            ctx["sp_radius"],
            ctx["key_mask"],
        )
        self.hist.reset_seats([0])
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)

    def bind(self, vector: Any, registry: Any = None) -> None:
        self.vector = vector
        self.obs_layout = ObservationLayout(vector.schema)
        self.target_schema = self.obs_layout

        n_seats = int(vector.count) * 2
        self.enc = SeatObservationEncoder(self.target_schema, vector.metadata, n_seats, self.bundle)
        self.hist = StreamingHistory(
            self.policy,
            n_seats,
            self.device,
            dtype=self.dtype,
        )
        self.mirror_id = int(vector.card_id("Mirror"))
        self.hand_card_cols = np.array(vector.schema.header["hand_card"], dtype=np.int32)
        self.ab_cmd_ticks_cols = np.array(vector.schema.header["ability_command_ticks"], dtype=np.int32)
        self.ab_unit_cols = np.array(vector.schema.header["ability_unit"], dtype=np.int32)
        self.pending_count_col = int(vector.schema.header["pending_count"][0])
        self.tick_col = int(vector.schema.header["tick"][0])
        self.ent_cnt_col = int(vector.schema.header["entity_count"][0])
        e4 = vector.schema.entity
        self.e_id_col = int(e4["id"])
        self.e_kind_col = int(e4["kind"])
        self.e_side_col = int(e4["side"])
        self.e_row_col = int(e4["row"])
        self.e_x_col = int(e4["x"])
        self.e_y_col = int(e4["y"])
        self.e_flg_col = int(e4["flags"])
        self.e_abt_col = int(e4["ability_ticks"])
        self.char_kind = int(vector.schema.kinds["character"])
        self.alive_flag = int(vector.schema.flags["alive"])
        self.step_count = np.zeros(n_seats, dtype=np.int32)
        self.rngs = {}
        self.ene_ab_state = {}
        self.ene_ab_prev = {}
        self.ene_ab_last_cast = {}
        self.last_ab_submit = {}
        self._warmup_kernels()

    def begin(self, env: int, seat: int, game: Any) -> None:
        assert self.enc is not None and self.hist is not None and self.step_count is not None
        slot = int(env) * 2 + int(seat)
        deck = list(game.deck)
        forms = [int(x) for x in game.slots]
        levels = [int(game.card_level)] * len(deck)
        self.enc.rebind_seat(slot, deck, forms=forms, levels=levels)
        self.hist.reset_seats([slot])
        self.step_count[slot] = 0
        self.rngs[slot] = game.rng if getattr(game, "rng", None) is not None else np.random.default_rng()
        self.ene_ab_state[slot] = [0, -1, -1, -1, -1]
        self.ene_ab_prev[slot] = {}
        self.ene_ab_last_cast[slot] = {}
        for k in range(len(self.ab_cmd_ticks_cols) if self.ab_cmd_ticks_cols is not None else 2):
            self.last_ab_submit.pop((slot, k), None)

    def end(self, env: int, seat: int) -> None:
        assert self.enc is not None and self.hist is not None and self.step_count is not None
        slot = int(env) * 2 + int(seat)
        self.enc.reset_seats([slot])
        self.hist.reset_seats([slot])
        self.step_count[slot] = 0
        self.rngs.pop(slot, None)
        self.ene_ab_state.pop(slot, None)
        self.ene_ab_prev.pop(slot, None)
        self.ene_ab_last_cast.pop(slot, None)
        for k in range(len(self.ab_cmd_ticks_cols) if self.ab_cmd_ticks_cols is not None else 2):
            self.last_ab_submit.pop((slot, k), None)

    def _fill_public_enemy_ability(self, obs4: np.ndarray, obs_exp: np.ndarray, slots: np.ndarray) -> None:
        """Reconstruct enemy ability impulses strictly from public Schema-4 entity `ability_ticks`."""
        assert self.obs_layout is not None
        h_ints = self.obs_layout.header_ints
        ab_base = self.obs_layout.ab_base
        for bi in range(len(slots)):
            slot = int(slots[bi])
            st = self.ene_ab_state.setdefault(slot, [0, -1, -1, -1, -1])
            prev_map = self.ene_ab_prev.setdefault(slot, {})
            last_cast_map = self.ene_ab_last_cast.setdefault(slot, {})
            tick = int(obs4[bi, self.tick_col])
            n_ent = min(max(int(obs4[bi, self.ent_cnt_col]), 0), self.obs_layout.max_entities)
            cur_map: dict[int, int] = {}
            if n_ent > 0:
                src_e_ints = self.obs_layout.src_entity_ints
                ents = obs4[bi, h_ints : h_ints + n_ent * src_e_ints].reshape(n_ent, src_e_ints)
                for row in ents:
                    if int(row[self.e_kind_col]) != self.char_kind or int(row[self.e_side_col]) != 1:
                        continue
                    if (int(row[self.e_flg_col]) & self.alive_flag) == 0:
                        continue
                    abt = int(row[self.e_abt_col])
                    eid = int(row[self.e_id_col])
                    if abt >= 0 and eid > 0:
                        cur_map[eid] = abt
                        prev_abt = prev_map.get(eid)
                        cast_tick = tick - abt
                        prev_cast = last_cast_map.get(eid)
                        is_new_cast = (prev_cast is None or cast_tick > prev_cast) and (
                            abt <= 5 or (prev_abt is not None and abt < prev_abt)
                        )
                        if is_new_cast:
                            last_cast_map[eid] = cast_tick
                            st[0] += 1
                            st[1] = int(row[self.e_row_col])
                            st[2] = cast_tick
                            st[3] = int(row[self.e_x_col])
                            st[4] = int(row[self.e_y_col])
            self.ene_ab_prev[slot] = cur_map
            obs_exp[bi, ab_base] = st[0]
            obs_exp[bi, ab_base + 1] = st[1]
            obs_exp[bi, ab_base + 2] = (tick - st[2]) if st[2] >= 0 else -1
            obs_exp[bi, ab_base + 3] = st[3]
            obs_exp[bi, ab_base + 4] = st[4]

    @torch.inference_mode()
    def act(self, envs: np.ndarray, seats: np.ndarray) -> np.ndarray:
        assert (
            self.vector is not None
            and self.enc is not None
            and self.hist is not None
            and self.step_count is not None
            and self.hand_card_cols is not None
        )
        b = len(envs)
        out_actions = np.zeros(b, dtype=np.int32)
        if b == 0:
            return out_actions

        first_ab = int(self.target_schema.first_ability)
        obs_raw = np.ascontiguousarray(self.vector.observations[envs, seats], dtype=np.int32)
        masks = np.array(self.vector.masks[envs, seats], dtype=np.int32, copy=True)

        # Mirror guard: disallow Mirror while another play is pending resolution.
        pending = obs_raw[:, self.pending_count_col] > 0
        tiles_4 = masks[:, 1:first_ab].reshape(b, 4, TILES) != 0
        if pending.any():
            mirror_slots = (obs_raw[:, self.hand_card_cols] == self.mirror_id) & pending[:, None]
            if mirror_slots.any():
                tiles_4[mirror_slots] = False
                masks[:, 1:first_ab] = tiles_4.reshape(b, 4 * TILES).astype(np.int32)

        slots = envs.astype(np.int64) * 2 + seats.astype(np.int64)

        # In-flight ability guard: suppress duplicate submissions while an ability command is
        # pending execution (including the final tick-20 boundary where command_ticks reaches 0).
        if self.ab_cmd_ticks_cols is not None and self.ab_unit_cols is not None:
            for k in range(len(self.ab_cmd_ticks_cols)):
                col_t = int(self.ab_cmd_ticks_cols[k])
                col_u = int(self.ab_unit_cols[k])
                ab_act = first_ab + k
                if ab_act >= masks.shape[1]:
                    continue
                in_flight = obs_raw[:, col_t] > 0
                if in_flight.any():
                    masks[in_flight, ab_act] = 0
                for row_i in range(b):
                    slot_i = int(slots[row_i])
                    prev_sub = self.last_ab_submit.get((slot_i, k))
                    if prev_sub is None:
                        continue
                    sub_tick, sub_unit = prev_sub
                    cur_tick = int(obs_raw[row_i, self.tick_col])
                    cur_unit = int(obs_raw[row_i, col_u])
                    if 0 <= (cur_tick - sub_tick) <= 20 and cur_unit == sub_unit and cur_unit > 0:
                        masks[row_i, ab_act] = 0
                    elif cur_tick - sub_tick > 20 or cur_unit != sub_unit:
                        self.last_ab_submit.pop((slot_i, k), None)
        assert self.obs_layout is not None
        obs_exp = _expand_obs(
            obs_raw,
            self.obs_layout.header_ints,
            self.obs_layout.max_entities,
            self.obs_layout.src_entity_ints,
            self.e_kind_col,
            self.char_kind,
        )
        self._fill_public_enemy_ability(obs_raw, obs_exp, slots)
        frames = self.step_count[slots]

        for fr in np.unique(frames).tolist():
            sub_idx = np.flatnonzero(frames == fr)
            sub_slots = slots[sub_idx]
            enc = self.enc.encode_step(sub_slots, obs_exp[sub_idx], masks[sub_idx], int(fr), pad_to=16)
            ctx = self.hist.step(enc, seat_idx=sub_slots)
            self.step_count[sub_slots] = int(fr) + 1
            gate_np = ctx["gate_logits"].detach().float().cpu().numpy()
            cand_np = ctx["cand_logits"].detach().float().cpu().numpy()
            legal_cand = enc["legal_cand"]
            m2n = enc["model_to_native_ab"]
            hdrs = enc["headers"]

            chosen_cm = np.full(len(sub_idx), -1, dtype=np.int32)
            play_local: list[int] = []
            for li in range(len(sub_idx)):
                slot = int(sub_slots[li])
                rng = self.rngs[slot]
                if not legal_cand[li].any():
                    continue
                if _draw_masked(gate_np[li], None, self.gate_temp, 1.0, rng) != 1:
                    continue
                cm = _draw_masked(cand_np[li], legal_cand[li], self.cand_temp, self.cand_top_p, rng)
                if cm < 0:
                    continue
                chosen_cm[li] = cm
                if cm < 4:
                    play_local.append(li)

            tile_logits_np: np.ndarray | None = None
            if play_local:
                play_idx_t = torch.tensor(play_local, device=self.device, dtype=torch.long)
                play_c_t = torch.tensor([int(chosen_cm[li]) for li in play_local], device=self.device, dtype=torch.long)
                cands_sel = ctx["cands"][play_idx_t]
                chosen_c_emb = cands_sel.gather(
                    1, play_c_t[:, None, None].expand(-1, 1, cands_sel.shape[-1])
                ).squeeze(1)
                t_logits = self.hist.tile_logits(
                    ctx["d"][play_idx_t],
                    chosen_c_emb,
                    ctx["board"][play_idx_t],
                    ctx["h_short"][play_idx_t],
                    ctx["sp_xy"][play_idx_t],
                    ctx["sp_radius"][play_idx_t],
                    ctx["key_mask"][play_idx_t],
                )
                tile_logits_np = t_logits.detach().float().cpu().numpy()

            play_pos = {li: pi for pi, li in enumerate(play_local)}
            for li in range(len(sub_idx)):
                row_i = int(sub_idx[li])
                slot = int(sub_slots[li])
                cm = int(chosen_cm[li])
                act = 0
                tl = -1
                if 0 <= cm < 4:
                    assert tile_logits_np is not None
                    tmask = tiles_4[row_i, cm]
                    if tmask.any():
                        tl = _draw_masked(
                            tile_logits_np[play_pos[li]], tmask, self.tile_temp, self.tile_top_p, self.rngs[slot]
                        )
                        if tl >= 0:
                            cand_act = 1 + cm * TILES + tl
                            if masks[row_i, cand_act] != 0:
                                act = cand_act
                elif cm in (4, 5):
                    nat_ab = int(m2n[li, cm - 4])
                    if nat_ab >= 0:
                        cand_act = first_ab + nat_ab
                        if masks[row_i, cand_act] != 0:
                            act = cand_act
                            if self.ab_unit_cols is not None and nat_ab < len(self.ab_unit_cols):
                                self.last_ab_submit[(slot, nat_ab)] = (
                                    int(obs_raw[row_i, self.tick_col]),
                                    int(obs_raw[row_i, int(self.ab_unit_cols[nat_ab])]),
                                )

                if act > 0:
                    out_actions[row_i] = act
                    self.enc.record_action(slot, cm, tl if cm < 4 else -1, int(fr), hdrs[li]["hand"])

        return out_actions

    def describe(self) -> dict[str, Any]:
        return {
            "name": "Mastermind v1",
            "kind": "mastermind-v1",
            "license": "AGPL-3.0-only",
            "runtime": "torch",
            "checkpoint": self.ckpt_path.name,
            "weights_sha256": self.weights_sha256,
            "tables_sha256": self.tables_sha256,
            "device": str(self.device),
            "dtype": str(self.dtype).replace("torch.", ""),
            "gate_temp": self.gate_temp,
            "cand_temp": self.cand_temp,
            "tile_temp": self.tile_temp,
            "cand_top_p": self.cand_top_p,
            "tile_top_p": self.tile_top_p,
        }


def make(model_path: str | Path | None = None, **kwargs: Any) -> MastermindBot:
    if model_path is not None:
        if "checkpoint" in kwargs and kwargs["checkpoint"] is not None:
            if Path(model_path).resolve() != Path(kwargs["checkpoint"]).resolve():
                raise ValueError(
                    f"Conflicting model_path={model_path!r} and checkpoint={kwargs['checkpoint']!r}"
                )
        else:
            kwargs["checkpoint"] = model_path
    return MastermindBot(**kwargs)
