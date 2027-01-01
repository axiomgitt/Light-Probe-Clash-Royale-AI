"""Native TowerBench ONNX Bot loader (crforge 16.635.8, Level 11)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import numpy as np
import onnxruntime as ort

try:
    from towerbench.bots import Bot
except ImportError:
    class Bot:  # fallback for standalone local testing outside towerbench-eval
        needs_fields: bool = False
        max_batch: int | None = None

        def bind(self, vector, registry=None) -> None:
            self.vector = vector

        def begin(self, env, seat, game) -> None:
            pass

        def end(self, env, seat) -> None:
            pass


_HAND_SLOTS = 4
_TILES = 18 * 32
_FIRST_ABILITY = 1 + _HAND_SLOTS * _TILES
_ABILITY_SLOTS = 2


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _draw(probs: np.ndarray, u: float) -> int:
    cdf = np.cumsum(probs, dtype=np.float64)
    total = float(cdf[-1])
    if total <= 0.0 or not np.isfinite(total):
        return int(np.argmax(probs))
    return min(int(np.searchsorted(cdf, max(float(u), 1e-12) * total, side="right")), len(probs) - 1)


def _sample_actions(
    first_logp: np.ndarray,
    tile_logp: np.ndarray,
    masks: np.ndarray,
    rngs: list[np.random.Generator],
    temp: float,
) -> np.ndarray:
    b = int(first_logp.shape[0])
    out = np.zeros(b, dtype=np.int32)
    inv_t = 1.0 / max(float(temp), 1e-6)
    for i in range(b):
        m = masks[i]
        flp = first_logp[i].astype(np.float64, copy=False)
        slot_open = [bool(m[1 + s * _TILES : 1 + (s + 1) * _TILES].any()) for s in range(_HAND_SLOTS)]
        ab_open = [bool(m[_FIRST_ABILITY + a] != 0) for a in range(_ABILITY_SLOTS)]
        if not (any(slot_open) or any(ab_open)):
            continue
        p_wait = float(np.clip(np.exp(flp[0]), 0.0, 1.0))
        if float(rngs[i].random()) < p_wait:
            continue
        act_open = np.array(slot_open + ab_open, dtype=bool)
        logits = np.where(act_open, flp[1:] * inv_t, -1e18)
        logits -= float(np.max(logits))
        probs = np.where(act_open, np.exp(logits), 0.0)
        choice = 1 + _draw(probs, float(rngs[i].random()))
        if 1 <= choice <= _HAND_SLOTS:
            slot = choice - 1
            tmask = m[1 + slot * _TILES : 1 + (slot + 1) * _TILES] != 0
            if not tmask.any():
                continue
            tl = tile_logp[i, slot].astype(np.float64, copy=False)
            t_logits = np.where(tmask, tl * inv_t, -1e18)
            t_logits -= float(np.max(t_logits))
            t_probs = np.where(tmask, np.exp(t_logits), 0.0)
            tile = _draw(t_probs, float(rngs[i].random()))
            act = 1 + slot * _TILES + tile
            out[i] = act if m[act] != 0 else 0
        else:
            ab = choice - 5
            act = _FIRST_ABILITY + ab
            out[i] = act if (0 <= ab < _ABILITY_SLOTS and m[act] != 0) else 0
    return out


class OnnxBot(Bot):
    """Self-contained ONNX Runtime bot conforming to `towerbench.bots.Bot`."""

    max_batch = 1

    def __init__(
        self,
        model_path: str | None = None,
        device: str = "cpu",
        temperature: float = 0.25,
        sha256: str | None = None,
        intra_threads: int = 1,
    ) -> None:
        self.model_path = Path(model_path) if model_path else (Path(__file__).resolve().parent / "model.onnx")
        self.model_sha256 = _sha256(self.model_path)
        if sha256 and sha256 != self.model_sha256:
            raise ValueError(f"model sha256 {self.model_sha256} != expected {sha256}")
        self.device = device
        self.temperature = float(temperature)
        self.intra_threads = int(intra_threads)
        self.sess: ort.InferenceSession | None = None
        self.provider: str = ""
        self.rngs: dict[tuple[int, int], np.random.Generator] = {}

    def _ensure_session(self) -> None:
        if self.sess is not None:
            return
        so = ort.SessionOptions()
        so.intra_op_num_threads = self.intra_threads
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        avail = ort.get_available_providers()
        want_cuda = self.device == "cuda" or (self.device == "auto" and "CUDAExecutionProvider" in avail)
        if want_cuda and "CUDAExecutionProvider" in avail:
            dev_env = os.environ.get("TOWERBENCH_TORCH_DEVICE", "")
            dev_id = int(dev_env.split(":")[1]) if ":" in dev_env else 0
            cuda_opts = {"device_id": dev_id, "cudnn_conv_algo_search": "HEURISTIC"}
            try:
                self.sess = ort.InferenceSession(
                    str(self.model_path),
                    sess_options=so,
                    providers=[("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"],
                )
            except Exception:
                self.sess = ort.InferenceSession(str(self.model_path), sess_options=so, providers=["CPUExecutionProvider"])
        else:
            self.sess = ort.InferenceSession(str(self.model_path), sess_options=so, providers=["CPUExecutionProvider"])
        self.provider = self.sess.get_providers()[0]
        self.max_batch = 16 if "CUDA" in self.provider else 1

    def bind(self, vector, registry=None) -> None:
        self.vector = vector
        self._ensure_session()

    def begin(self, env: int, seat: int, game) -> None:
        self.rngs[(int(env), int(seat))] = game.rng

    def end(self, env: int, seat: int) -> None:
        self.rngs.pop((int(env), int(seat)), None)

    def act(self, envs: np.ndarray, seats: np.ndarray) -> np.ndarray:
        self._ensure_session()
        assert self.sess is not None
        obs = np.ascontiguousarray(self.vector.observations[envs, seats], dtype=np.int32)
        masks = np.ascontiguousarray(self.vector.masks[envs, seats], dtype=bool)
        rngs = [self.rngs[(int(e), int(s))] for e, s in zip(envs.tolist(), seats.tolist())]
        outs = self.sess.run(["first_logp", "tile_logp"], {"observations": obs, "masks": masks})
        return _sample_actions(outs[0], outs[1], masks, rngs, self.temperature)

    def describe(self) -> dict:
        return {
            "kind": "onnx-policy",
            "model_sha256": self.model_sha256,
            "provider": self.provider,
            "temperature": self.temperature,
        }


def make(**kwargs) -> OnnxBot:
    return OnnxBot(**kwargs)
