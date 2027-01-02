"""Mastermind's network run by ONNX Runtime instead of PyTorch: the same weights, the same numbers, about half the time.

The author's network is made of thousands of very small operations, and PyTorch spends more time starting each one than
computing it. On the first use the network is converted on this PC (a few seconds) and kept in CACHE; nothing is
downloaded. The conversion is compared with the author's network before it is used. If anything fails, the caller keeps
the author's PyTorch network: slower, same play.
The converted files hold the author's weights: same licence (GNU AGPL-3.0-only), never published with Light.
"""
from __future__ import annotations

import os
import warnings
from pathlib import Path
from typing import Any

import numpy as np

VERSION = 1                 # raise it when Step, Tiles or the names below change: old files are then converted again
OPSET = 17
CACHE = Path(__file__).resolve().parent.parent / "third_party" / "mastermind" / "cache"
IN = ("role", "identity", "buff_ids", "nums", "prev", "ability_card", "legal_cand", "ability_unit_slot", "cos", "sin",
      "k0", "v0", "k1", "v1", "long_valid", "ks", "vs", "short_valid")
OUT = ("d", "cands", "gate_logits", "cand_logits", "board", "key_mask", "sp_xy", "sp_radius", "h_short",
       "nk0", "nv0", "nk1", "nv1", "nks", "nvs")
TILE_IN = ("d", "cand", "board", "h_short", "sp_xy", "sp_radius", "key_mask")
MAX_DIFFERENCE = 2e-3       # on numbers whose size is about 1 to 10


def _networks(policy: Any):
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    class Step(nn.Module):
        """StreamingHistory.step for one seat; the memory comes in and the new line of it goes out."""

        def __init__(self) -> None:
            super().__init__()
            self.p = policy

        @staticmethod
        def attention(q, k, v, kb, vb, valid):
            keys, values = torch.cat([kb, k], dim=2), torch.cat([vb, v], dim=2)
            ok = torch.cat([valid, torch.ones((1, k.shape[2]), dtype=torch.bool)], dim=1)
            return F.scaled_dot_product_attention(q, keys, values, attn_mask=ok[:, None, None])

        def forward(self, role, identity, buff_ids, nums, prev, ability_card, legal_cand, unit_slot, cos, sin,
                    k0, v0, k1, v1, long_valid, ks, vs, short_valid):
            p = self.p
            board, key_mask, sp_xy, sp_radius = p.encode_board(role, identity, buff_ids, nums)
            cond = p.conditioning_embed(1, board.dtype)
            scene = p.extract_scene_tokens(board, key_mask)
            h = p.make_long_token(board[:, 0], p.short_pool_proj(scene), prev, cond)[:, None, :]
            new = []
            for block, kb, vb in zip(p.long_blocks, (k0, k1), (v0, v1)):
                q, k, v = block.project_qkv_step(h, cos[:, None], sin[:, None])
                new += [k, v]
                h = h + block.out(self.attention(q, k, v, kb, vb, long_valid).transpose(1, 2).reshape(1, 1, -1))
                h = h + block.ffn(block.norm2(h))
            h_long = p.long_norm(h[:, 0])
            short = scene + p.scene_slot_emb
            n = p.config.scene_tokens
            block = p.short_blocks[0]
            q, k, v = block.project_qkv_step(short, cos[:, None].expand(1, n, -1), sin[:, None].expand(1, n, -1))
            new += [k, v]
            short = short + block.out(self.attention(q, k, v, ks, vs, short_valid).transpose(1, 2).reshape(1, n, -1))
            short = short + block.ffn(block.norm2(short))
            h_short = p.short_norm(short)
            d = p.fuse_decision(h_long, p.short_pool_proj(h_short), cond, board, key_mask)
            heroes = board.gather(1, unit_slot.clamp(min=0)[..., None].expand(-1, -1, board.shape[-1]))
            cands = p.build_candidates(board, identity, ability_card, heroes, unit_slot >= 0)
            return (d, cands, p.gate_logits(d, cands, legal_cand), p.cand_logits(d, cands, legal_cand), board, key_mask,
                    sp_xy, sp_radius, h_short, *new)

    class Tiles(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.head = policy.tile_head

        def forward(self, *x):
            return self.head(*x)

    return Step().eval(), Tiles().eval()


def _where_things_are(role: Any, nums: Any) -> tuple[Any, Any, Any]:
    """The author's _extract_spatial_meta, written without changing a tensor in place (the converter cannot do it)."""
    import torch
    from mastermind import features as f
    a, b = f.TOWERS_START, f.UNITS_START
    dead = (role[:, a:b] == f.ROLE_TOWER) & (nums[:, a:b, f.TOWER_COL_DESTROYED] > 0.5)
    seen = role != f.ROLE_PAD
    seen = torch.cat([seen[:, :a], seen[:, a:b] & ~dead, seen[:, b:]], dim=1)
    kind, x = role[:, a:], nums[:, a:]
    aimed = (kind == f.ROLE_EFFECT) & (x[..., f.EFFECT_COL_USE_AIM_GEO] > 0.5)
    aim = torch.stack([x[..., f.EFFECT_COL_AIM_X], x[..., f.EFFECT_COL_AIM_Y]], dim=-1)
    area = (kind == f.ROLE_EFFECT) & (x[..., f.EFFECT_COL_IS_AREA] > 0.5)
    radius = torch.where(area, x[..., f.EFFECT_COL_RADIUS] * 5.0, torch.zeros_like(x[..., 0]))
    return seen, torch.where(aimed[..., None], aim, x[..., :2]), radius


def _export(net: Any, args: tuple, path: Path, names_in: tuple, names_out: tuple, axes: dict) -> None:
    import torch
    try:
        from torch.onnx._internal.torchscript_exporter import onnx_proto_utils as proto
    except ImportError:                                         # PyTorch 2.5
        from torch.onnx._internal import onnx_proto_utils as proto
    kept = proto._add_onnxscript_fn
    proto._add_onnxscript_fn = lambda model, _opsets: model     # it only asks for the "onnx" package, which is not needed
    part = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with torch.no_grad():
            torch.onnx.export(net, args, str(part), input_names=list(names_in), output_names=list(names_out),
                              dynamic_axes=axes, opset_version=OPSET, do_constant_folding=True, dynamo=False)
        os.replace(part, path)
    finally:
        proto._add_onnxscript_fn = kept
        part.unlink(missing_ok=True)


def _session(path: Path, threads: int) -> Any:
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.intra_op_num_threads, o.inter_op_num_threads = threads, 1
    o.log_severity_level = 3
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")       # leave the processor to the game
    return ort.InferenceSession(str(path), o, providers=["CPUExecutionProvider"])


class FastHistory:
    """Same role as the author's StreamingHistory, for one seat."""

    def __init__(self, history: Any, step: Any, tiles: Any) -> None:
        self.author, self._step, self._tiles = history, step, tiles
        c = history.cfg
        h, k = history.n_heads, history.head_dim
        self.nl, self.ns = history.long_window, history.short_window
        self.long = [np.zeros((1, h, self.nl, k), np.float32) for _ in range(4)]
        self.short = [np.zeros((1, h, self.ns, c.scene_tokens, k), np.float32) for _ in range(2)]
        self.step_cpu = np.zeros(history.n_seats, dtype=np.int64)

    def reset_seats(self, _seats: Any = None) -> None:
        self.step_cpu.fill(0)
        for a in self.long + self.short:
            a.fill(0)

    def _feed(self, enc: dict[str, Any]) -> dict[str, np.ndarray]:
        from mastermind.features import UNITS_START
        if enc["role"].shape[1] <= UNITS_START:        # nothing on the field: one empty line, which the network ignores
            enc = {**enc, **{k: np.pad(enc[k], ((0, 0), (0, 1)) + ((0, 0),) * (enc[k].ndim - 2))
                             for k in ("role", "identity", "buff_ids", "nums")}}
        t = int(self.step_cpu[0])
        self.author._ensure_rope(t)
        # Lines of the memory that are filled, without the one this step replaces.
        lv, sv = (np.arange(n) < min(t, n) for n in (self.nl, self.ns))
        lv[t % self.nl] = sv[t % self.ns] = False
        n = self.short[0].shape[3]
        h, k = self.short[0].shape[1], self.short[0].shape[4]
        f = {x: np.ascontiguousarray(enc[x], dtype=np.int64)
             for x in ("role", "identity", "buff_ids", "ability_card", "ability_unit_slot")}
        f["nums"], f["prev"] = (np.ascontiguousarray(enc[x], dtype=np.float32) for x in ("nums", "prev"))
        f["legal_cand"] = np.ascontiguousarray(enc["legal_cand"], dtype=np.bool_)
        f["cos"], f["sin"] = self.author._rope_cos[t:t + 1].numpy(), self.author._rope_sin[t:t + 1].numpy()
        f["k0"], f["v0"], f["k1"], f["v1"] = self.long
        f["ks"], f["vs"] = (a.reshape(1, h, self.ns * n, k) for a in self.short)
        f["long_valid"], f["short_valid"] = lv[None], np.repeat(sv, n)[None]
        return f

    def step(self, enc: dict[str, Any], seat_idx: Any = None) -> dict[str, Any]:
        import torch
        out = dict(zip(OUT, self._step.run(list(OUT), self._feed(enc))))
        t = int(self.step_cpu[0])
        for ring, name in zip(self.long, ("nk0", "nv0", "nk1", "nv1")):
            ring[0, :, t % self.nl] = out.pop(name)[0, :, 0]
        for ring, name in zip(self.short, ("nks", "nvs")):
            ring[0, :, t % self.ns] = out.pop(name)[0]
        self.step_cpu[0] = t + 1
        return {k: torch.from_numpy(v) for k, v in out.items()}

    def tile_logits(self, *x: Any) -> Any:
        import torch
        return torch.from_numpy(self._tiles.run(None, {n: v.contiguous().numpy() for n, v in zip(TILE_IN, x)})[0])


def _picture(units: int, seed: int) -> dict[str, np.ndarray]:
    """A made-up board that uses every kind of token, to convert and to compare."""
    from mastermind import features as f
    r = np.random.default_rng(seed)
    n = f.UNITS_START + units
    role = np.zeros((1, n), np.int64)
    role[0, 0] = f.ROLE_MATCH
    role[0, f.HAND_START:f.PUBLIC_START] = f.ROLE_CARD
    role[0, f.PUBLIC_START:f.PUBLIC_START + 5] = f.ROLE_PUBLIC
    role[0, f.LAST_SLOT] = f.ROLE_LAST
    role[0, f.TOWERS_START:f.UNITS_START] = f.ROLE_TOWER
    role[0, f.UNITS_START:] = [(f.ROLE_UNIT, f.ROLE_EFFECT, f.ROLE_UNIT, f.ROLE_PENDING)[i % 4] for i in range(units)]
    identity = np.where(role > 0, r.integers(2, 100, (1, n)), 0)
    slots = np.array([[f.UNITS_START if units else -1, -1]])
    return {"role": role, "identity": identity, "buff_ids": r.integers(0, 20, (1, n, f.BUFF_SLOTS)),
            "nums": r.random((1, n, f.MAX_NUM_DIM)).astype(np.float32), "prev": r.random((1, f.PREV_DIM)).astype(np.float32),
            "ability_card": np.array([[int(identity[0, f.HAND_START]), 0]]), "ability_unit_slot": slots,
            "legal_cand": np.array([[True, False, True, True, bool(units), False]])}


def _tile_args(ctx: dict[str, Any], card: int) -> tuple:
    return (ctx["d"], ctx["cands"][:, card], ctx["board"], ctx["h_short"], ctx["sp_xy"], ctx["sp_radius"], ctx["key_mask"])


def _same(author: Any, fast: FastHistory, rounds: int = 3) -> float:
    """Largest difference between the two networks over a short made-up match, memory included."""
    worst = 0.0
    author.reset_seats([0])
    fast.reset_seats()
    for i, units in enumerate((0, 3, 17, 40, 1, 9, 90, 5) * rounds):
        enc = _picture(units, i)
        a, b = author.step(enc, np.array([0])), fast.step(enc)
        for k in ("gate_logits", "cand_logits", "d"):
            worst = max(worst, float((a[k] - b[k]).abs().max()))
        if i % 4 == 0:
            worst = max(worst, float((author.tile_logits(*_tile_args(a, 2)) - fast.tile_logits(*_tile_args(b, 2))).abs().max()))
    author.reset_seats([0])
    fast.reset_seats()
    return worst


def _convert(bot: Any, history: Any, paths: list[Path]) -> None:
    import sys
    import torch
    model = sys.modules["mastermind.model"]
    paths[0].parent.mkdir(parents=True, exist_ok=True)
    print("[MASTERMIND] first use: preparing the fast mode for this PC (about 10 seconds, only once)...", flush=True)
    rms, model._HAS_F_RMS_NORM = model._HAS_F_RMS_NORM, False          # the author's own second way to write the same norm
    bot.policy._extract_spatial_meta = _where_things_are
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            step, tiles = _networks(bot.policy)
            enc = _picture(21, 0)
            f = FastHistory(history, None, None)._feed(enc)
            _export(step, tuple(torch.from_numpy(f[k]) for k in IN), paths[0], IN, OUT,
                    {k: {1: "n"} for k in ("role", "identity", "buff_ids", "nums", "board", "key_mask")}
                    | {k: {1: "ns"} for k in ("sp_xy", "sp_radius")})
            args = _tile_args(history.step(enc, np.array([0])), 0)
            _export(tiles, tuple(x.clone() for x in args), paths[1], TILE_IN, ("tile_logits",),
                    {k: {1: "n"} for k in ("board", "key_mask")} | {k: {1: "ns"} for k in ("sp_xy", "sp_radius")})
    finally:
        model._HAS_F_RMS_NORM = rms
        del bot.policy._extract_spatial_meta                           # back to the author's
        history.reset_seats([0])


def _on_card(history: Any, sessions: tuple, paths: list[Path], threads: int) -> tuple:
    """With the DirectML option (onnx_card.py): each of the two networks goes to the graphics card when the card gives
    the same numbers and is faster, on inputs of a short made-up match. Without it, or on any error: as they are."""
    import onnx_card
    if not onnx_card.WANTED:
        return sessions
    try:
        seen = tuple(onnx_card.Recorder(s) for s in sessions)
        _same(history, FastHistory(history, *seen), rounds=1)
        return tuple(onnx_card.faster(f"Mastermind {kind}", s, p, threads, r.feeds)
                     for kind, s, p, r in zip(("step", "tiles"), sessions, paths, seen))
    except Exception as err:
        print(f"[GPU] Mastermind: the graphics card could not be used ({type(err).__name__}: {str(err)[:200]}) -> the processor plays", flush=True)
        return sessions


def build(bot: Any, history: Any, threads: int, cache: Path = CACHE) -> tuple[Any, Any]:
    """The two ONNX Runtime sessions, converted first if needed. Raises when they do not match the author's network."""
    tag = f"{bot.weights_sha256[:16]}-v{VERSION}"
    paths = [cache / f"step-{tag}.onnx", cache / f"tiles-{tag}.onnx"]
    for ready in ([True, False] if all(p.is_file() for p in paths) else [False]):
        if not ready:
            _convert(bot, history, paths)
        try:
            sessions = tuple(_session(p, threads) for p in paths)
            diff = _same(history, FastHistory(history, *sessions), rounds=1 if ready else 3)
            if diff <= MAX_DIFFERENCE:
                return _on_card(history, sessions, paths, threads)
            problem: Exception = RuntimeError(f"the converted network differs from the author's ({diff:.4f})")
        except Exception as err:
            problem = err
        sessions = None                       # Windows does not delete a file that is still open
        for p in paths:                       # a damaged file: made again once
            p.unlink(missing_ok=True)
    raise problem
