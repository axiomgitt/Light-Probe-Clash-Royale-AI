"""Pure-PyTorch streaming KV-ring rollout state for MastermindActor (CUDA & CPU)."""
from __future__ import annotations

from typing import Any

import numpy as np
import torch
import torch.nn.functional as F

from .model import MastermindActor, rope_cos_sin


class StreamingHistory:
    """Maintains per-seat Dual-Stream causal KV ring buffers (64s Macro + 4s Tactical)."""

    def __init__(
        self,
        policy: MastermindActor,
        n_seats: int,
        device: torch.device,
        *,
        dtype: torch.dtype = torch.float32,
        initial_rope_len: int = 1600,
    ) -> None:
        self.policy = policy
        self.cfg = policy.config
        self.n_seats = int(n_seats)
        self.device = torch.device(device)
        self.dtype = dtype
        self.long_window = int(self.cfg.long_window)
        self.short_window = int(self.cfg.short_window)
        self.scene_tokens = int(self.cfg.scene_tokens)
        self.n_heads = int(self.cfg.n_heads)
        self.head_dim = int(self.cfg.head_dim)

        H, K = self.n_heads, self.head_dim
        self.long_k0 = torch.zeros((self.n_seats, H, self.long_window, K), device=self.device, dtype=self.dtype)
        self.long_v0 = torch.zeros((self.n_seats, H, self.long_window, K), device=self.device, dtype=self.dtype)
        self.long_k1 = torch.zeros((self.n_seats, H, self.long_window, K), device=self.device, dtype=self.dtype)
        self.long_v1 = torch.zeros((self.n_seats, H, self.long_window, K), device=self.device, dtype=self.dtype)
        self.short_k = torch.zeros(
            (self.n_seats, H, self.short_window, self.scene_tokens, K), device=self.device, dtype=self.dtype
        )
        self.short_v = torch.zeros(
            (self.n_seats, H, self.short_window, self.scene_tokens, K), device=self.device, dtype=self.dtype
        )
        self._rings = ((self.long_k0, self.long_v0), (self.long_k1, self.long_v1), (self.short_k, self.short_v))
        self.step_cpu = np.zeros(self.n_seats, dtype=np.int64)

        self._rope_cos = torch.empty((0, self.head_dim // 2), device=self.device, dtype=self.dtype)
        self._rope_sin = torch.empty((0, self.head_dim // 2), device=self.device, dtype=self.dtype)
        self._rope_cos_s = torch.empty((0, self.scene_tokens, self.head_dim // 2), device=self.device, dtype=self.dtype)
        self._rope_sin_s = torch.empty((0, self.scene_tokens, self.head_dim // 2), device=self.device, dtype=self.dtype)
        self._ensure_rope(initial_rope_len)

    def _ensure_rope(self, max_t: int) -> None:
        if max_t < self._rope_cos.shape[0]:
            return
        new_len = max(int(max_t) + 256, max(1600, self._rope_cos.shape[0] * 2))
        pos = torch.arange(new_len, device=self.device, dtype=torch.long)
        cos, sin = rope_cos_sin(pos, self.head_dim, self.device, self.dtype)
        self._rope_cos = cos
        self._rope_sin = sin
        self._rope_cos_s = cos[:, None, :].expand(new_len, self.scene_tokens, -1).contiguous()
        self._rope_sin_s = sin[:, None, :].expand(new_len, self.scene_tokens, -1).contiguous()

    @torch.inference_mode()
    def reset_seats(self, seat_indices: list[int] | np.ndarray | None = None) -> None:
        if seat_indices is None:
            for kb, vb in self._rings:
                kb.zero_()
                vb.zero_()
            self.step_cpu.fill(0)
            return
        seats = np.asarray(seat_indices, dtype=np.int64).ravel()
        if seats.size == 0:
            return
        idx = torch.as_tensor(seats, device=self.device, dtype=torch.long)
        for kb, vb in self._rings:
            kb.index_fill_(0, idx, 0)
            vb.index_fill_(0, idx, 0)
        self.step_cpu[seats] = 0

    @staticmethod
    def _indexed_attention(
        q: torch.Tensor,
        k: torch.Tensor,
        v: torch.Tensor,
        seats: torch.Tensor,
        slots: torch.Tensor,
        lengths: torch.Tensor,
        kb: torch.Tensor,
        vb: torch.Tensor,
    ) -> torch.Tensor:
        macro = kb.ndim == 4
        kb[seats, :, slots] = (k[:, :, 0] if macro else k).to(kb.dtype)
        vb[seats, :, slots] = (v[:, :, 0] if macro else v).to(vb.dtype)
        keys = kb.index_select(0, seats).flatten(2, -2).to(q.dtype)
        values = vb.index_select(0, seats).flatten(2, -2).to(q.dtype)
        valid = torch.arange(kb.shape[2], device=q.device)[None] < lengths[:, None]
        if not macro:
            valid = valid.repeat_interleave(q.shape[2], dim=1)
        return F.scaled_dot_product_attention(q, keys, values, attn_mask=valid[:, None, None])

    @torch.inference_mode()
    def step(self, enc: dict[str, Any], seat_idx: np.ndarray) -> dict[str, torch.Tensor]:
        seats_np = np.ascontiguousarray(seat_idx, dtype=np.int64)
        times_np = self.step_cpu[seats_np]
        self._ensure_rope(int(times_np.max()))

        role = torch.as_tensor(enc["role"], device=self.device)
        identity = torch.as_tensor(enc["identity"], device=self.device)
        buff_ids = torch.as_tensor(enc["buff_ids"], device=self.device)
        nums = torch.as_tensor(enc["nums"], device=self.device)
        prev = torch.as_tensor(enc["prev"], device=self.device)
        ability_card = torch.as_tensor(enc["ability_card"], device=self.device)
        legal_cand = torch.as_tensor(enc["legal_cand"], device=self.device)
        ability_unit_slot = torch.as_tensor(enc["ability_unit_slot"], device=self.device)
        seats = torch.as_tensor(seats_np, device=self.device, dtype=torch.long)
        times = torch.as_tensor(times_np, device=self.device, dtype=torch.long)

        cos_l = self._rope_cos[times, None]
        sin_l = self._rope_sin[times, None]
        cos_s = self._rope_cos_s[times]
        sin_s = self._rope_sin_s[times]
        slot_l = torch.remainder(times, self.long_window)
        slot_s = torch.remainder(times, self.short_window)
        len_l = (times + 1).clamp_max(self.long_window)
        len_s = (times + 1).clamp_max(self.short_window)

        use_amp = self.device.type == "cuda" and self.dtype == torch.bfloat16
        p = self.policy
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_amp):
            board, key_mask, sp_xy, sp_radius = p.encode_board(role, identity, buff_ids, nums)
            cond = p.conditioning_embed(role.shape[0], board.dtype)
            scene = p.extract_scene_tokens(board, key_mask)
            long_in = p.make_long_token(board[:, 0], p.short_pool_proj(scene), prev, cond)

            h = long_in.to(self.dtype)[:, None, :]
            for block, ring in zip(p.long_blocks, self._rings[:2]):
                q_l, k_l, v_l = block.project_qkv_step(h, cos_l, sin_l)
                attn_l = self._indexed_attention(q_l, k_l, v_l, seats, slot_l, len_l, *ring)
                h = h + block.out(attn_l.transpose(1, 2).reshape_as(h))
                h = h + block.ffn(block.norm2(h))
            h_long = p.long_norm(h[:, 0])

            short = scene.to(self.dtype) + p.scene_slot_emb.to(self.dtype)
            blk_s = p.short_blocks[0]
            q_s, k_s, v_s = blk_s.project_qkv_step(short, cos_s, sin_s)
            attn_s = self._indexed_attention(q_s, k_s, v_s, seats, slot_s, len_s, *self._rings[2])
            short = short + blk_s.out(attn_s.transpose(1, 2).reshape_as(short))
            short = short + blk_s.ffn(blk_s.norm2(short))
            h_short = p.short_norm(short)
            pool = p.short_pool_proj(h_short)

            d = p.fuse_decision(h_long, pool, cond, board, key_mask)
            cands = p.build_candidates(board, identity, ability_card, *p.gather_heroes(board, role, ability_unit_slot))
            gate_logits = p.gate_logits(d, cands, legal_cand)
            cand_logits = p.cand_logits(d, cands, legal_cand)

        self.step_cpu[seats_np] = times_np + 1
        return {
            "d": d,
            "cands": cands,
            "gate_logits": gate_logits,
            "cand_logits": cand_logits,
            "board": board,
            "key_mask": key_mask,
            "sp_xy": sp_xy,
            "sp_radius": sp_radius,
            "h_short": h_short,
        }

    @torch.inference_mode()
    def tile_logits(
        self,
        d: torch.Tensor,
        chosen_c_emb: torch.Tensor,
        board: torch.Tensor,
        h_short: torch.Tensor,
        sp_xy: torch.Tensor,
        sp_radius: torch.Tensor,
        key_mask: torch.Tensor,
    ) -> torch.Tensor:
        use_amp = self.device.type == "cuda" and self.dtype == torch.bfloat16
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_amp):
            return self.policy.tile_head(d, chosen_c_emb, board, h_short, sp_xy, sp_radius, key_mask)
