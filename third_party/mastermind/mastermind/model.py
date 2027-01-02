"""Generic pure-PyTorch Mastermind actor network (no custom kernels or native extensions)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F

from . import ARCHITECTURE, FEATURE_REVISION
from .features import (
    BUFF_SLOTS,
    DECK_START,
    EFFECT_COL_AIM_X,
    EFFECT_COL_AIM_Y,
    EFFECT_COL_IS_AREA,
    EFFECT_COL_RADIUS,
    EFFECT_COL_USE_AIM_GEO,
    HAND_START,
    HEIGHT,
    LAST_SLOT,
    MATCH_SLOT,
    MAX_UNITS,
    MISC_CAND_BASE,
    MISC_CMD_BASE,
    MISC_ENE_ABILITY,
    MISC_ENE_IMP,
    MISC_ENE_KIND_BASE,
    MISC_ENE_MIRROR,
    PREV_DIM,
    PREV_ENE_AB_ENTITY,
    PREV_ENE_AB_FLAG,
    PREV_ENE_AB_HAS_XY,
    PREV_ENE_AB_X,
    PREV_ENE_AB_Y,
    PUBLIC_START,
    ROLE_CARD,
    ROLE_EFFECT,
    ROLE_LAST,
    ROLE_MATCH,
    ROLE_PAD,
    ROLE_PENDING,
    ROLE_PUBLIC,
    ROLE_SPECS,
    ROLE_TOWER,
    ROLE_UNIT,
    TILES,
    TOWER_COL_DESTROYED,
    TOWERS_START,
    UNITS_START,
    WIDTH,
)
from .tables import BUFF_VOCAB_SIZE, CARD_VOCAB_SIZE, ENTITY_VOCAB_SIZE, MISC_VOCAB_SIZE

_HAS_F_RMS_NORM = hasattr(F, "rms_norm")


@dataclass
class MastermindConfig:
    architecture: str = ARCHITECTURE
    feature_revision: str = FEATURE_REVISION
    d_model: int = 384
    n_heads: int = 12
    board_layers: int = 5
    board_ff: int = 768
    geo_dim: int = 48
    geo_rbf_centers: tuple[float, ...] = (0.5, 1.0, 2.0, 3.0, 4.5, 6.5, 10.0, 16.0)
    long_layers: int = 2
    long_window: int = 128
    long_ff: int = 512
    short_layers: int = 1
    short_window: int = 16
    scene_tokens: int = 8
    scene_ff: int = 384
    short_ff: int = 512
    post_fuse_ff: int = 448
    gate_hidden: int = 192
    tile_ff: int = 384
    conv_channels: int = 64
    conv_scatter_dim: int = 32
    plr_freqs: int = 8
    role_mlp_hidden: int = 192
    card_vocab: int = CARD_VOCAB_SIZE
    entity_vocab: int = ENTITY_VOCAB_SIZE
    buff_vocab: int = BUFF_VOCAB_SIZE
    misc_vocab: int = MISC_VOCAB_SIZE

    @property
    def head_dim(self) -> int:
        return self.d_model // self.n_heads

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["geo_rbf_centers"] = list(self.geo_rbf_centers)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MastermindConfig":
        valid = {}
        for k, v in data.items():
            if k in cls.__dataclass_fields__:
                valid[k] = tuple(v) if k == "geo_rbf_centers" else v
        return cls(**valid)


def _fp32_linear(x: torch.Tensor, layer: nn.Linear) -> torch.Tensor:
    w = layer.weight if layer.weight.dtype == torch.float32 else layer.weight.float()
    b = None if layer.bias is None else (layer.bias if layer.bias.dtype == torch.float32 else layer.bias.float())
    return F.linear(x, w, b)


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float = 1e-6):
        super().__init__()
        self.eps = float(eps)
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        orig = x.dtype
        if _HAS_F_RMS_NORM and orig == torch.float32 and self.weight.dtype == torch.float32:
            return F.rms_norm(x, (x.shape[-1],), self.weight, self.eps)
        xf = x.float()
        if _HAS_F_RMS_NORM:
            y = F.rms_norm(xf, (xf.shape[-1],), self.weight.float(), self.eps)
        else:
            y = xf * torch.rsqrt(xf.pow(2).mean(dim=-1, keepdim=True) + self.eps) * self.weight.float()
        return y.to(orig)


class SwiGLU(nn.Module):
    def __init__(self, d_model: int, d_ff: int):
        super().__init__()
        self.w_gate_val = nn.Linear(d_model, 2 * d_ff, bias=False)
        self.w_out = nn.Linear(d_ff, d_model, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        g, v = self.w_gate_val(x).chunk(2, dim=-1)
        return self.w_out(F.silu(g) * v)


def rope_cos_sin(positions: torch.Tensor, head_dim: int, device: torch.device, dtype: torch.dtype):
    half = head_dim // 2
    inv_freq = 1.0 / (10000.0 ** (torch.arange(0, half, device=device, dtype=torch.float32) / half))
    angles = positions.to(device=device, dtype=torch.float32)[:, None] * inv_freq[None, :]
    return angles.cos().to(dtype), angles.sin().to(dtype)


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    x1, x2 = x[..., 0::2], x[..., 1::2]
    if cos.dim() == 2:
        c = cos[None, None, :, :]
        s = sin[None, None, :, :]
    else:
        c = cos[:, None, :, :]
        s = sin[:, None, :, :]
    y1 = x1 * c - x2 * s
    y2 = x1 * s + x2 * c
    return torch.stack((y1, y2), dim=-1).flatten(-2)


def _rbf_geo_features(
    xy_q: torch.Tensor,
    xy_k: torch.Tensor,
    centers: torch.Tensor,
    inv_two_var: torch.Tensor,
    out_dtype: torch.dtype,
    return_dist: bool,
) -> tuple[torch.Tensor, torch.Tensor | None]:
    with torch.amp.autocast(xy_k.device.type, enabled=False):
        qf = xy_q.float()[:, :, None, :]
        kf = xy_k.float()[:, None, :, :]
        dx = qf[..., 0] - kf[..., 0]
        dy = qf[..., 1] - kf[..., 1]
        dist_tiles = torch.sqrt((dx * float(WIDTH)) ** 2 + (dy * float(HEIGHT)) ** 2 + 1e-8)
        dist_norm = dist_tiles / math.hypot(float(WIDTH), float(HEIGHT))
        diff_r = dist_tiles.unsqueeze(-1) - centers
        rbf = torch.exp(-(diff_r * diff_r) * inv_two_var)
        raw = torch.stack([dx, dy, dx.abs(), dy.abs(), dist_norm], dim=-1)
        feat = torch.cat([raw, rbf], dim=-1).to(out_dtype)
    return feat, (dist_tiles if return_dist else None)


def _masked_geo_sdpa(
    q: torch.Tensor,
    k: torch.Tensor,
    v: torch.Tensor,
    bias: torch.Tensor,
    valid: torch.Tensor,
) -> torch.Tensor:
    bias = bias.masked_fill(~valid[:, None, None, :], -10000.0)
    out = F.scaled_dot_product_attention(q, k, v, attn_mask=bias)
    out = torch.where(valid.any(-1)[:, None, None, None], out, v.mean(2, keepdim=True))
    return out.transpose(1, 2).contiguous()


class PeriodicEncoder(nn.Module):
    """Periodic Fourier embeddings on continuous columns + FP32 MLP."""

    def __init__(self, n_cont: int, n_flag: int, d_model: int, hidden: int = 192, n_freqs: int = 8):
        super().__init__()
        self.n_cont = n_cont
        self.n_flag = n_flag
        log_f = torch.linspace(math.log(0.25), math.log(16.0), n_freqs)
        self.freqs = nn.Parameter(log_f.exp().unsqueeze(0).repeat(n_cont, 1))
        in_dim = n_cont * (2 * n_freqs + 1) + n_flag
        self.fc1 = nn.Linear(in_dim, hidden)
        self.fc2 = nn.Linear(hidden, d_model)
        self.norm = RMSNorm(d_model)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        orig_dtype = x.dtype
        with torch.amp.autocast(x.device.type, enabled=False):
            xf = x.float()
            xc = xf[..., : self.n_cont]
            ang = 2.0 * math.pi * xc.unsqueeze(-1) * self.freqs.float()
            per = torch.cat([torch.sin(ang), torch.cos(ang), xc.unsqueeze(-1)], dim=-1).flatten(-2)
            if self.n_flag > 0:
                feat = torch.cat([per, xf[..., self.n_cont : self.n_cont + self.n_flag]], dim=-1)
            else:
                feat = per
            h = F.silu(_fp32_linear(feat, self.fc1))
            out = self.norm(_fp32_linear(h, self.fc2))
        return out.to(orig_dtype)


class Periodic2D(nn.Module):
    def __init__(self, d_model: int, n_freqs: int = 8):
        super().__init__()
        log_f = torch.linspace(math.log(0.25), math.log(16.0), n_freqs)
        self.freqs = nn.Parameter(log_f.exp().unsqueeze(0).repeat(2, 1))
        in_dim = 2 * (2 * n_freqs + 1)
        self.fc1 = nn.Linear(in_dim, d_model)
        self.fc2 = nn.Linear(d_model, d_model)

    def forward(self, xy: torch.Tensor) -> torch.Tensor:
        orig_dtype = xy.dtype
        with torch.amp.autocast(xy.device.type, enabled=False):
            xf = xy.float()
            ang = 2.0 * math.pi * xf.unsqueeze(-1) * self.freqs.float()
            per = torch.cat([torch.sin(ang), torch.cos(ang), xf.unsqueeze(-1)], dim=-1).flatten(-2)
            out = _fp32_linear(F.silu(_fp32_linear(per, self.fc1)), self.fc2)
        return out.to(orig_dtype)


class RBFGeoFeatures(nn.Module):
    def __init__(self, centers: tuple[float, ...], out_dim: int):
        super().__init__()
        c_t = torch.tensor(centers, dtype=torch.float32)
        widths = torch.clamp(c_t * 0.45, min=0.35)
        self.register_buffer("centers", c_t, persistent=False)
        self.register_buffer("inv_two_var", 0.5 / (widths * widths), persistent=False)
        in_dim = 5 + len(centers)
        self.net = nn.Sequential(
            nn.Linear(in_dim, out_dim),
            nn.SiLU(),
            nn.Linear(out_dim, out_dim),
            nn.SiLU(),
        )


class SpatialBlock(nn.Module):
    def __init__(self, d_model: int, n_heads: int, d_ff: int, geo_dim: int):
        super().__init__()
        self.n_heads = n_heads
        self.head_dim = d_model // n_heads
        self.norm1 = RMSNorm(d_model)
        self.qkv = nn.Linear(d_model, 3 * d_model, bias=False)
        self.q_norm = RMSNorm(self.head_dim)
        self.k_norm = RMSNorm(self.head_dim)
        self.geo_proj = nn.Linear(geo_dim, n_heads)
        self.out = nn.Linear(d_model, d_model, bias=False)
        self.norm2 = RMSNorm(d_model)
        self.ffn = SwiGLU(d_model, d_ff)

    def forward(self, x: torch.Tensor, sb: torch.Tensor | None, key_mask: torch.Tensor) -> torch.Tensor:
        M, N, D = x.shape
        H, K = self.n_heads, self.head_dim
        q, k, v = self.qkv(self.norm1(x)).view(M, N, 3, H, K).unbind(dim=2)
        q = self.q_norm(q).transpose(1, 2)
        k = self.k_norm(k).transpose(1, 2)
        v = v.transpose(1, 2)
        attn_bias = torch.zeros((M, H, N, N), device=q.device, dtype=q.dtype)
        if sb is not None and sb.shape[1] > 0:
            Ns = sb.shape[1]
            attn_bias[:, :, TOWERS_START : TOWERS_START + Ns, TOWERS_START : TOWERS_START + Ns] = (
                sb.to(q.dtype).permute(0, 3, 1, 2)
            )
        y = _masked_geo_sdpa(q, k, v, attn_bias, key_mask).reshape(M, N, D)
        x = x + self.out(y)
        x = x + self.ffn(self.norm2(x))
        return x


class TemporalBlock(nn.Module):
    def __init__(self, d_model: int, n_heads: int, d_ff: int):
        super().__init__()
        self.n_heads = n_heads
        self.head_dim = d_model // n_heads
        self.norm1 = RMSNorm(d_model)
        self.qkv = nn.Linear(d_model, 3 * d_model, bias=False)
        self.q_norm = RMSNorm(self.head_dim)
        self.k_norm = RMSNorm(self.head_dim)
        self.out = nn.Linear(d_model, d_model, bias=False)
        self.norm2 = RMSNorm(d_model)
        self.ffn = SwiGLU(d_model, d_ff)

    def project_qkv_step(self, x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor):
        B, Lq, _ = x.shape
        H, K = self.n_heads, self.head_dim
        q, k, v = self.qkv(self.norm1(x)).view(B, Lq, 3, H, K).unbind(dim=2)
        q = apply_rope(self.q_norm(q).transpose(1, 2), cos, sin)
        k = apply_rope(self.k_norm(k).transpose(1, 2), cos, sin)
        v = v.transpose(1, 2)
        return q, k, v


class CrossAttnBlock(nn.Module):
    def __init__(self, d_model: int, n_heads: int, d_ff: int):
        super().__init__()
        self.n_heads = n_heads
        self.head_dim = d_model // n_heads
        self.q_norm_in = RMSNorm(d_model)
        self.kv_norm_in = RMSNorm(d_model)
        self.wq = nn.Linear(d_model, d_model, bias=False)
        self.wkv = nn.Linear(d_model, 2 * d_model, bias=False)
        self.q_norm = RMSNorm(self.head_dim)
        self.k_norm = RMSNorm(self.head_dim)
        self.out = nn.Linear(d_model, d_model, bias=False)
        self.norm2 = RMSNorm(d_model)
        self.ffn = SwiGLU(d_model, d_ff)

    def forward(self, q_in: torch.Tensor, kv_in: torch.Tensor, key_mask: torch.Tensor | None = None) -> torch.Tensor:
        M, Q, D = q_in.shape
        if q_in.device.type == "cpu" and M == 1 and key_mask is not None:
            valid_mask = key_mask[0]
            if bool(valid_mask.any()):
                kv_in = kv_in[:, valid_mask]
                key_mask = None
        N = kv_in.shape[1]
        H, K = self.n_heads, self.head_dim
        q = self.q_norm(self.wq(self.q_norm_in(q_in)).view(M, Q, H, K)).transpose(1, 2)
        k, v = self.wkv(self.kv_norm_in(kv_in)).view(M, N, 2, H, K).unbind(dim=2)
        k = self.k_norm(k).transpose(1, 2)
        v = v.transpose(1, 2)
        mask = None
        if key_mask is not None:
            mask = torch.zeros((M, 1, 1, N), device=q.device, dtype=q.dtype)
            mask = mask.masked_fill(~key_mask[:, None, None, :], -10000.0)
        y = F.scaled_dot_product_attention(q, k, v, attn_mask=mask)
        y = y.transpose(1, 2).contiguous().view(M, Q, D)
        x = q_in + self.out(y)
        x = x + self.ffn(self.norm2(x))
        return x


class SceneSelfAttention(nn.Module):
    def __init__(self, dim: int, heads: int):
        super().__init__()
        self.heads = heads
        self.norm = RMSNorm(dim)
        self.qkv = nn.Linear(dim, 3 * dim, bias=False)
        self.q_norm = RMSNorm(dim // heads)
        self.k_norm = RMSNorm(dim // heads)
        self.out = nn.Linear(dim, dim, bias=False)

    def forward(self, scene: torch.Tensor) -> torch.Tensor:
        b, s, d = scene.shape
        q, k, v = self.qkv(self.norm(scene)).view(b, s, 3, self.heads, d // self.heads).unbind(2)
        y = F.scaled_dot_product_attention(
            self.q_norm(q).transpose(1, 2), self.k_norm(k).transpose(1, 2), v.transpose(1, 2)
        )
        return scene + self.out(y.transpose(1, 2).reshape(b, s, d))


class FiLMResBlock(nn.Module):
    def __init__(self, channels: int, d_cond: int):
        super().__init__()
        self.gn1 = nn.GroupNorm(8, channels)
        self.film = nn.Linear(d_cond, 2 * channels)
        self.conv1 = nn.Conv2d(channels, channels, kernel_size=3, padding=1)
        self.gn2 = nn.GroupNorm(8, channels)
        self.conv2 = nn.Conv2d(channels, channels, kernel_size=3, padding=1)

    def forward(self, x: torch.Tensor, ctx: torch.Tensor) -> torch.Tensor:
        gamma, beta = self.film(ctx).chunk(2, dim=-1)
        h = self.gn1(x)
        h = h * (1.0 + gamma[:, :, None, None]) + beta[:, :, None, None]
        h = self.conv1(F.silu(h))
        h = self.conv2(F.silu(self.gn2(h)))
        return x + h


class HybridTileHead(nn.Module):
    """576-tile cross-attention with RBF geo bias + two-resolution FiLM ResNet."""

    def __init__(self, cfg: MastermindConfig):
        super().__init__()
        D = cfg.d_model
        H = cfg.n_heads
        K = D // H
        C = cfg.conv_channels
        S = cfg.conv_scatter_dim

        self.n_heads = H
        self.head_dim = K
        self.ctx_proj = nn.Linear(2 * D, D)
        self.tile_pos = Periodic2D(D, n_freqs=cfg.plr_freqs)

        gy, gx = torch.meshgrid(
            (torch.arange(HEIGHT, dtype=torch.float32) + 0.5) / HEIGHT,
            (torch.arange(WIDTH, dtype=torch.float32) + 0.5) / WIDTH,
            indexing="ij",
        )
        tile_xy = torch.stack([gx.reshape(-1), gy.reshape(-1)], dim=-1)
        self.register_buffer("tile_xy", tile_xy, persistent=False)
        river_side = (gy >= 0.5).float()
        coord_planes = torch.stack([gx, gy, river_side], dim=0)
        self.register_buffer("coord_planes", coord_planes, persistent=False)

        self.q_norm_in = RMSNorm(D)
        self.kv_norm_in = RMSNorm(D)
        self.wq = nn.Linear(D, D, bias=False)
        self.wkv = nn.Linear(D, 2 * D, bias=False)
        self.q_norm = RMSNorm(K)
        self.k_norm = RMSNorm(K)
        self.tile_geo_enc = RBFGeoFeatures(cfg.geo_rbf_centers, 32)
        self.tile_geo_proj = nn.Linear(32, H)
        self.out = nn.Linear(D, D, bias=False)
        self.norm2 = RMSNorm(D)
        self.ffn = SwiGLU(D, cfg.tile_ff)
        self.head_norm = RMSNorm(D)
        self.score_attn = nn.Linear(D, 1, bias=False)

        self.scatter_proj = nn.Linear(D, S)
        self.conv_in = nn.Conv2d(S + 3, C, kernel_size=3, padding=1)
        self.res1 = FiLMResBlock(C, D)
        self.res_low = FiLMResBlock(C, D)
        self.res2 = FiLMResBlock(C, D)
        self.conv_norm_out = nn.GroupNorm(8, C)
        self.score_conv = nn.Conv2d(C, 1, kernel_size=1, bias=False)

    def _scatter_to_grid(
        self,
        sp_feats: torch.Tensor,
        sp_xy: torch.Tensor,
        sp_valid: torch.Tensor,
        sp_radius: torch.Tensor,
        dist_tile_sp: torch.Tensor | None = None,
    ) -> torch.Tensor:
        P, Ns, S = sp_feats.shape
        grid = torch.zeros((P, S, HEIGHT * WIDTH), device=sp_feats.device, dtype=sp_feats.dtype)
        if Ns == 0:
            return grid.view(P, S, HEIGHT, WIDTH)

        is_aoe = sp_valid & (sp_radius > 0.1)
        is_point = sp_valid & (~is_aoe)

        fx = (sp_xy[..., 0].float() * WIDTH - 0.5).clamp(0.0, WIDTH - 1.0)
        fy = (sp_xy[..., 1].float() * HEIGHT - 0.5).clamp(0.0, HEIGHT - 1.0)
        x0 = fx.floor().long().clamp(max=WIDTH - 1)
        y0 = fy.floor().long().clamp(max=HEIGHT - 1)
        x1 = (x0 + 1).clamp(max=WIDTH - 1)
        y1 = (y0 + 1).clamp(max=HEIGHT - 1)
        wx = (fx - x0.float()).to(sp_feats.dtype)
        wy = (fy - y0.float()).to(sp_feats.dtype)
        pmask = is_point.to(sp_feats.dtype)

        src = sp_feats.transpose(1, 2)
        for idx_flat, w in (
            (y0 * WIDTH + x0, (1.0 - wx) * (1.0 - wy) * pmask),
            (y0 * WIDTH + x1, wx * (1.0 - wy) * pmask),
            (y1 * WIDTH + x0, (1.0 - wx) * wy * pmask),
            (y1 * WIDTH + x1, wx * wy * pmask),
        ):
            grid.scatter_add_(2, idx_flat[:, None, :].expand(P, S, Ns), src * w[:, None, :])

        if dist_tile_sp is not None:
            d_tile = dist_tile_sp.transpose(1, 2)
        else:
            txy = self.tile_xy[None, None, :, :]
            sxy = sp_xy.float()[:, :, None, :]
            dx_t = (txy[..., 0] - sxy[..., 0]) * WIDTH
            dy_t = (txy[..., 1] - sxy[..., 1]) * HEIGHT
            d_tile = torch.sqrt(dx_t * dx_t + dy_t * dy_t + 1e-8)
        w_aoe = torch.sigmoid((sp_radius.float()[:, :, None] - d_tile) * 3.0)
        w_aoe = w_aoe * is_aoe.float()[:, :, None]
        w_aoe = w_aoe / torch.sqrt(w_aoe.sum(dim=-1, keepdim=True).clamp_min(1.0))
        grid = grid + torch.einsum("pns,pnk->psk", sp_feats, w_aoe.to(sp_feats.dtype))
        return grid.view(P, S, HEIGHT, WIDTH)

    def forward(
        self,
        d: torch.Tensor,
        cand_emb: torch.Tensor,
        board: torch.Tensor,
        h_short: torch.Tensor,
        sp_xy: torch.Tensor,
        sp_radius: torch.Tensor,
        board_key_mask: torch.Tensor,
    ) -> torch.Tensor:
        P, N, D = board.shape
        Ms = h_short.shape[1]
        Ns = sp_xy.shape[1]
        H, K = self.n_heads, self.head_dim

        ctx = F.silu(self.ctx_proj(torch.cat([d, cand_emb], dim=-1)))
        q0 = self.tile_pos(self.tile_xy).to(d.dtype)[None, :, :] + ctx[:, None, :]

        kv_in = torch.cat([board, h_short], dim=1)
        q = self.q_norm(self.wq(self.q_norm_in(q0)).view(P, TILES, H, K)).transpose(1, 2)
        k, v = self.wkv(self.kv_norm_in(kv_in)).view(P, N + Ms, 2, H, K).unbind(dim=2)
        k = self.k_norm(k).transpose(1, 2)
        v = v.transpose(1, 2)

        attn_bias = torch.zeros((P, H, TILES, N + Ms), device=q.device, dtype=q.dtype)
        dist_tile_sp: torch.Tensor | None = None
        if Ns > 0:
            txy_b = self.tile_xy[None, :, :].expand(P, -1, -1)
            feat, dist_tile_sp = _rbf_geo_features(
                txy_b,
                sp_xy,
                self.tile_geo_enc.centers,
                self.tile_geo_enc.inv_two_var,
                q.dtype,
                return_dist=True,
            )
            l1: nn.Linear = self.tile_geo_enc.net[0]  # type: ignore[assignment]
            l2: nn.Linear = self.tile_geo_enc.net[2]  # type: ignore[assignment]
            h1 = F.silu(F.linear(feat, l1.weight.to(q.dtype), l1.bias.to(q.dtype)))
            h2 = F.silu(F.linear(h1, l2.weight.to(q.dtype), l2.bias.to(q.dtype)))
            sb = F.linear(h2, self.tile_geo_proj.weight.to(q.dtype), self.tile_geo_proj.bias.to(q.dtype))
            attn_bias[:, :, :, TOWERS_START : TOWERS_START + Ns] = sb.permute(0, 3, 1, 2)

        kv_valid = torch.cat([board_key_mask, torch.ones((P, Ms), device=d.device, dtype=torch.bool)], dim=1)
        y = _masked_geo_sdpa(q, k, v, attn_bias, kv_valid)
        tile_feat = q0 + self.out(y.reshape(P, TILES, D))
        tile_feat = tile_feat + self.ffn(self.norm2(tile_feat))
        tile_feat_norm = self.head_norm(tile_feat)
        logits_attn = self.score_attn(tile_feat_norm).squeeze(-1)

        sp_valid = board_key_mask[:, TOWERS_START : TOWERS_START + Ns]
        sp_feats = self.scatter_proj(board[:, TOWERS_START : TOWERS_START + Ns])
        grid = self._scatter_to_grid(sp_feats, sp_xy, sp_valid, sp_radius, dist_tile_sp=dist_tile_sp)
        planes = self.coord_planes.to(grid.dtype)[None, :, :, :].expand(P, -1, -1, -1)
        g = self.conv_in(torch.cat([grid, planes], dim=1))
        g_hi = self.res1(g, ctx)
        g_lo = self.res_low(F.avg_pool2d(g_hi, 2), ctx)
        g_up = F.interpolate(g_lo, size=(HEIGHT, WIDTH), mode="nearest")
        g = self.res2(g_hi + g_up, ctx)
        g_act = F.silu(self.conv_norm_out(g))
        logits_conv = self.score_conv(g_act).reshape(P, TILES)
        return logits_attn.float() + logits_conv.float()


def _live_slots(role: torch.Tensor, slots: torch.Tensor | None) -> torch.Tensor:
    if slots is None:
        return role.new_full((role.shape[0], 2), -1, dtype=torch.long)
    slots = slots.long()
    limit = min(role.shape[1], UNITS_START + MAX_UNITS)
    valid = (slots >= UNITS_START) & (slots < limit)
    valid &= role.gather(1, slots.clamp(0, role.shape[1] - 1)) == ROLE_UNIT
    return torch.where(valid, slots, -1)


def _hero_tokens(board: torch.Tensor, slots: torch.Tensor) -> torch.Tensor:
    safe = slots.clamp(0, board.shape[1] - 1)
    values = board.gather(1, safe[..., None].expand(-1, -1, board.shape[-1]))
    return torch.where((slots == safe)[..., None], values, 0.0)


class MastermindActor(nn.Module):
    """Inference-only Mastermind v1 actor (19,355,347 active parameters, pure PyTorch)."""

    def __init__(self, config: MastermindConfig | None = None):
        super().__init__()
        cfg = config or MastermindConfig()
        if (cfg.architecture, cfg.feature_revision) != (ARCHITECTURE, FEATURE_REVISION):
            raise ValueError(f"Incompatible Mastermind checkpoint identity: {cfg.architecture}/{cfg.feature_revision}")
        if (cfg.long_layers, cfg.short_layers) != (2, 1):
            raise ValueError("Mastermind requires long_layers=2 and short_layers=1")
        self.config = cfg
        D = cfg.d_model
        H = cfg.n_heads

        self.card_emb = nn.Embedding(cfg.card_vocab, D, padding_idx=0)
        self.entity_emb = nn.Embedding(cfg.entity_vocab, D, padding_idx=0)
        self.buff_emb = nn.Embedding(cfg.buff_vocab, D, padding_idx=0)
        self.misc_emb = nn.Embedding(cfg.misc_vocab, D, padding_idx=ROLE_PAD)
        self.cond_emb = nn.Parameter(torch.zeros(D))

        self.role_encoders = nn.ModuleDict({
            str(r): PeriodicEncoder(c, f, D, hidden=cfg.role_mlp_hidden, n_freqs=cfg.plr_freqs)
            for r, (c, f) in ROLE_SPECS.items()
        })

        self.geo_basis_enc = RBFGeoFeatures(cfg.geo_rbf_centers, cfg.geo_dim)
        self.board_blocks = nn.ModuleList([
            SpatialBlock(D, H, cfg.board_ff, cfg.geo_dim) for _ in range(cfg.board_layers)
        ])
        self.board_norm = RMSNorm(D)

        self.scene_queries = nn.Parameter(torch.empty(cfg.scene_tokens, D))
        self.scene_cross = CrossAttnBlock(D, H, cfg.scene_ff)
        self.scene_self_attn = SceneSelfAttention(D, H)
        self.short_pool_proj = nn.Sequential(
            nn.Linear(D, 64), nn.Flatten(start_dim=-2), nn.Linear(64 * cfg.scene_tokens, D)
        )

        self.ene_ab_xy_enc = Periodic2D(D, n_freqs=cfg.plr_freqs)
        self.prev_xy_enc = Periodic2D(D, n_freqs=cfg.plr_freqs)
        self.ene_prev_xy_enc = Periodic2D(D, n_freqs=cfg.plr_freqs)
        self.long_combine = nn.Linear(3 * D, D)
        self.long_blocks = nn.ModuleList([
            TemporalBlock(D, H, cfg.long_ff) for _ in range(cfg.long_layers)
        ])
        self.long_norm = RMSNorm(D)

        self.scene_slot_emb = nn.Parameter(torch.empty(cfg.scene_tokens, D))
        self.short_blocks = nn.ModuleList([
            TemporalBlock(D, H, cfg.short_ff) for _ in range(cfg.short_layers)
        ])
        self.short_norm = RMSNorm(D)

        self.fuse_proj = nn.Linear(2 * D, D)
        self.fuse_norm = RMSNorm(D)
        self.post_fuse = CrossAttnBlock(D, H, cfg.post_fuse_ff)
        self.dec_norm = RMSNorm(D)

        self.gate_cand_q = nn.Linear(D, D // 2, bias=False)
        self.gate_cand_k = nn.Linear(D, D // 2, bias=False)
        self.gate_fc1 = nn.Linear(2 * D, cfg.gate_hidden)
        self.gate_fc2 = nn.Linear(cfg.gate_hidden, 2)

        self.cand_q = nn.Linear(D, D, bias=False)
        self.cand_k = nn.Linear(D, D, bias=False)
        self.cand_q_norm = RMSNorm(D)
        self.cand_k_norm = RMSNorm(D)
        self.cand_logit_scale = nn.Parameter(torch.zeros(()))

        self.hero_absent_emb = nn.Parameter(torch.empty(D))
        self.hero_ptr = nn.Linear(2 * D, D)
        self.tile_head = HybridTileHead(cfg)

    def conditioning_embed(self, batch_size: int, dtype: torch.dtype) -> torch.Tensor:
        return self.cond_emb.to(dtype).unsqueeze(0).expand(batch_size, -1)

    def _extract_spatial_meta(
        self,
        role_l: torch.Tensor,
        nums: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        M, N = role_l.shape
        km = (role_l != ROLE_PAD).clone()
        if N > TOWERS_START:
            t_end = min(N, TOWERS_START + 6)
            dead_tower = (role_l[:, TOWERS_START:t_end] == ROLE_TOWER) & (
                nums[:, TOWERS_START:t_end, TOWER_COL_DESTROYED] > 0.5
            )
            km[:, TOWERS_START:t_end] &= ~dead_tower

        Ns = max(0, N - TOWERS_START)
        if Ns > 0:
            sp_roles = role_l[:, TOWERS_START:]
            sp_nums = nums[:, TOWERS_START:]
            raw_xy = sp_nums[..., :2]
            use_aim = (sp_roles == ROLE_EFFECT) & (sp_nums[..., EFFECT_COL_USE_AIM_GEO] > 0.5)
            aim_xy = torch.stack([sp_nums[..., EFFECT_COL_AIM_X], sp_nums[..., EFFECT_COL_AIM_Y]], dim=-1)
            sp_xy = torch.where(use_aim[..., None], aim_xy, raw_xy)
            is_aoe_eff = (sp_roles == ROLE_EFFECT) & (sp_nums[..., EFFECT_COL_IS_AREA] > 0.5)
            sp_radius = torch.where(is_aoe_eff, sp_nums[..., EFFECT_COL_RADIUS] * 5.0, torch.zeros_like(sp_nums[..., 0]))
        else:
            sp_xy = torch.zeros((M, 0, 2), device=role_l.device, dtype=nums.dtype)
            sp_radius = torch.zeros((M, 0), device=role_l.device, dtype=nums.dtype)
        return km, sp_xy, sp_radius

    def _compute_board_geo_biases(self, sp_xy: torch.Tensor, dtype: torch.dtype) -> torch.Tensor | None:
        n_layers = len(self.board_blocks)
        if n_layers == 0 or sp_xy.shape[1] == 0:
            return None
        feat, _ = _rbf_geo_features(
            sp_xy, sp_xy, self.geo_basis_enc.centers, self.geo_basis_enc.inv_two_var, dtype, return_dist=False
        )
        l1: nn.Linear = self.geo_basis_enc.net[0]  # type: ignore[assignment]
        l2: nn.Linear = self.geo_basis_enc.net[2]  # type: ignore[assignment]
        h1 = F.silu(F.linear(feat, l1.weight.to(dtype), l1.bias.to(dtype)))
        h2 = F.silu(F.linear(h1, l2.weight.to(dtype), l2.bias.to(dtype)))
        w3 = torch.cat([blk.geo_proj.weight for blk in self.board_blocks], dim=0).to(dtype)
        b3 = torch.cat([blk.geo_proj.bias for blk in self.board_blocks], dim=0).to(dtype)
        sb = F.linear(h2, w3, b3)
        return sb.view(sp_xy.shape[0], sp_xy.shape[1], sp_xy.shape[1], n_layers, self.config.n_heads).permute(
            3, 0, 1, 2, 4
        )

    def encode_board(
        self,
        role: torch.Tensor,
        identity: torch.Tensor,
        buff_ids: torch.Tensor,
        nums: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        M, N = role.shape
        role_l = role.long()
        ident_l = identity.long()

        role_idx = role_l.clamp(0, self.config.misc_vocab - 1)
        is_card_role = (role_l == ROLE_CARD) | (role_l == ROLE_PUBLIC) | (role_l == ROLE_LAST) | (role_l == ROLE_PENDING)
        is_ent_role = (role_l == ROLE_TOWER) | (role_l == ROLE_UNIT) | (role_l == ROLE_EFFECT)
        card_idx = torch.where(is_card_role, ident_l.clamp(0, self.config.card_vocab - 1), 0)
        entity_idx = torch.where(is_ent_role, ident_l.clamp(0, self.config.entity_vocab - 1), 0)
        b_clamped = torch.where((role_l == ROLE_UNIT)[..., None], buff_ids.long().clamp(0, self.config.buff_vocab - 1), 0)

        tok = (
            self.misc_emb(role_idx)
            + self.card_emb(card_idx)
            + self.entity_emb(entity_idx)
            + self.buff_emb(b_clamped).sum(dim=-2)
        )
        dt = tok.dtype
        zero_s = torch.zeros((), device=tok.device, dtype=dt)

        def numeric(r: int, rows: torch.Tensor) -> torch.Tensor:
            return self.role_encoders[str(r)](rows[..., : sum(ROLE_SPECS[r])]).to(dt)

        parts = []
        for r, start, end in (
            (ROLE_MATCH, MATCH_SLOT, HAND_START),
            (ROLE_CARD, HAND_START, PUBLIC_START),
            (ROLE_PUBLIC, PUBLIC_START, LAST_SLOT),
            (ROLE_LAST, LAST_SLOT, TOWERS_START),
            (ROLE_TOWER, TOWERS_START, UNITS_START),
        ):
            values = numeric(r, nums[:, start:end])
            parts.append(torch.where((role_l[:, start:end] == r)[..., None], values, zero_s))

        if N > UNITS_START:
            rows = nums[:, UNITS_START:]
            kinds = role_l[:, UNITS_START:, None]
            values = zero_s
            for r in (ROLE_UNIT, ROLE_EFFECT, ROLE_PENDING):
                values = torch.where(kinds == r, numeric(r, rows), values)
            parts.append(values)

        x = tok + torch.cat(parts, dim=1)
        key_mask, sp_xy, sp_radius = self._extract_spatial_meta(role_l, nums)
        sb_all = self._compute_board_geo_biases(sp_xy, x.dtype)
        for bi, blk in enumerate(self.board_blocks):
            sb_i = None if sb_all is None else sb_all[bi]
            x = blk(x, sb_i, key_mask)
        return self.board_norm(x), key_mask, sp_xy, sp_radius

    def extract_scene_tokens(self, board: torch.Tensor, key_mask: torch.Tensor) -> torch.Tensor:
        q = self.scene_queries.to(board.dtype)[None].expand(board.shape[0], -1, -1)
        return self.scene_self_attn(self.scene_cross(q, board, key_mask=key_mask))

    def make_long_token(
        self,
        board_global: torch.Tensor,
        scene_macro: torch.Tensor,
        prev: torch.Tensor,
        cond: torch.Tensor,
    ) -> torch.Tensor:
        if prev.shape[-1] != PREV_DIM:
            raise ValueError(f"Expected prev dim {PREV_DIM}, got {prev.shape[-1]}")
        cmd_id = (MISC_CMD_BASE + prev[..., 0].long().clamp(0, 3)).clamp(0, self.config.misc_vocab - 1)
        own_cid = prev[..., 1].long().clamp(0, self.config.card_vocab - 1)
        has_own_xy = (prev[..., 0] > 0.5) & (prev[..., 0] < 1.5)
        xy_emb = torch.where(
            has_own_xy[..., None],
            self.prev_xy_enc(prev[..., 2:4]).to(board_global.dtype),
            torch.zeros_like(board_global),
        )
        ene_flag = (MISC_ENE_IMP + (prev[..., 5] > 0.5).long()).clamp(0, self.config.misc_vocab - 1)
        ene_cid = prev[..., 4].long().clamp(0, self.config.card_vocab - 1)
        has_ene_xy = (prev[..., 5] > 0.5) & (prev[..., 9] > 0.5)
        ene_xy_emb = torch.where(
            has_ene_xy[..., None],
            self.ene_prev_xy_enc(prev[..., 6:8]).to(board_global.dtype),
            torch.zeros_like(board_global),
        )
        ene_kind_id = (MISC_ENE_KIND_BASE + prev[..., 8].long().clamp(0, 5)).clamp(0, self.config.misc_vocab - 1)
        ene_mirror_id = (MISC_ENE_MIRROR + (prev[..., 10] > 0.5).long()).clamp(0, self.config.misc_vocab - 1)

        ab_entity = prev[..., PREV_ENE_AB_ENTITY].long().clamp(0, self.config.entity_vocab - 1)
        ab_flag = MISC_ENE_ABILITY + (prev[..., PREV_ENE_AB_FLAG] > 0.5).long()
        ab_xy = self.ene_ab_xy_enc(prev[..., PREV_ENE_AB_X : PREV_ENE_AB_Y + 1])
        prev_emb = (
            self.entity_emb(ab_entity)
            + self.misc_emb(ab_flag)
            + torch.where((prev[..., PREV_ENE_AB_HAS_XY] > 0.5)[..., None], ab_xy.to(board_global.dtype), 0.0)
            + self.misc_emb(cmd_id)
            + self.card_emb(own_cid)
            + xy_emb
            + self.misc_emb(ene_flag)
            + self.card_emb(ene_cid)
            + ene_xy_emb
            + self.misc_emb(ene_kind_id)
            + self.misc_emb(ene_mirror_id)
        ).to(board_global.dtype)
        return self.long_combine(torch.cat([board_global, scene_macro, prev_emb], dim=-1)) + cond

    def fuse_decision(
        self,
        h_long: torch.Tensor,
        h_short_pool: torch.Tensor,
        cond: torch.Tensor,
        board: torch.Tensor,
        board_key_mask: torch.Tensor,
    ) -> torch.Tensor:
        q = self.fuse_norm(self.fuse_proj(torch.cat([h_long, h_short_pool], dim=-1)) + cond)[:, None, :]
        d = self.post_fuse(q, board, key_mask=board_key_mask).squeeze(1)
        return self.dec_norm(d)

    @staticmethod
    def gather_heroes(board: torch.Tensor, role: torch.Tensor, ability_unit_slot: torch.Tensor | None):
        slots = _live_slots(role, ability_unit_slot)
        return _hero_tokens(board, slots), slots >= 0

    def build_candidates(
        self,
        board: torch.Tensor,
        identity: torch.Tensor,
        ability_card: torch.Tensor,
        heroes: torch.Tensor | None = None,
        hero_valid: torch.Tensor | None = None,
    ) -> torch.Tensor:
        tag = self.misc_emb.weight[MISC_CAND_BASE : MISC_CAND_BASE + 3].to(board.dtype)
        hand = board[:, HAND_START : HAND_START + 4] + tag[0]
        ids = identity[:, HAND_START : DECK_START + 8]
        own = board[:, HAND_START : DECK_START + 8]
        cid = ability_card.long()
        matches = (ids[:, None, :] == cid[..., None]) & (cid[..., None] > 1)
        first = matches.float().argmax(-1, keepdim=True)
        token = own.gather(1, first.expand(-1, -1, board.shape[-1]))
        fallback = self.card_emb(cid.clamp(0, self.config.card_vocab - 1)).to(board.dtype)
        card = torch.where(matches.any(-1, keepdim=True), token, fallback)
        absent = self.hero_absent_emb.to(board.dtype)
        unit = absent.expand_as(card) if heroes is None else torch.where(hero_valid[..., None], heroes, absent)
        ability = self.hero_ptr(torch.cat((card, unit), dim=-1)) + tag[1:]
        return torch.cat((hand, ability), dim=1)

    def gate_logits(self, d: torch.Tensor, cands: torch.Tensor, legal_cand: torch.Tensor) -> torch.Tensor:
        gq = self.gate_cand_q(d)
        gk = self.gate_cand_k(cands)
        attn = torch.einsum("md,mcd->mc", gq, gk) / math.sqrt(gq.shape[-1])
        can_act = legal_cand.any(dim=-1)
        safe_mask = legal_cand.clone()
        safe_mask[:, 0] = safe_mask[:, 0] | (~can_act)
        w = F.softmax(attn.masked_fill(~safe_mask, -10000.0).float(), dim=-1).to(cands.dtype)
        w = w * can_act.to(cands.dtype)[:, None]
        legal_pool = torch.einsum("mc,mcd->md", w, cands)
        h = F.silu(self.gate_fc1(torch.cat([d, legal_pool], dim=-1)))
        logits = self.gate_fc2(h).clone()
        logits[..., 1] = logits[..., 1].masked_fill(~can_act, -10000.0)
        return logits

    def cand_logits(self, d: torch.Tensor, cands: torch.Tensor, legal_cand: torch.Tensor) -> torch.Tensor:
        q = self.cand_q_norm(self.cand_q(d))
        k = self.cand_k_norm(self.cand_k(cands))
        scale = self.cand_logit_scale.exp().clamp(max=10.0).to(q.dtype) / math.sqrt(self.config.d_model)
        scores = torch.einsum("md,mcd->mc", q, k) * scale
        return scores.masked_fill(~legal_cand, -10000.0)
