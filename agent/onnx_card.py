"""The ONNX models on the graphics card of any brand (AMD, Intel, NVIDIA), through DirectML. Optional, see dml_pack.py.

Nothing of this file is used unless the session was started with "--onnx-card": the player switched the option on
and downloaded the DirectML pack. The processor's session is always made first, exactly as without the option, and
it is the one that plays until the card has shown, on real inputs, that it gives the same numbers and is clearly
faster. So the option does not make the AI think slower than the processor does.

Real inputs matter: on an empty field the card looked faster than the processor on the PC this was written on, and
three times slower with units on the field. So nothing is decided on made-up empty inputs:
- GolemSmash and CRYPtonite (Live): the processor plays; some of the battle's own decisions are kept, a thread gives
  the same inputs to the card, and the card takes over only if it wins. It is watched afterwards too.
- Mastermind's fast mode (faster): its check already plays a short made-up match with units, whose inputs are used.

A card that fails later (driver restarted, memory taken by the game) gives the decision back to the processor's
session at once, for the rest of the session.
"""
from __future__ import annotations

import collections
import os
import statistics
import threading
import time
from typing import Any

FLAG = "--onnx-card"
WANTED = False              # set by the bridge, once the pack's ONNX Runtime is the one that is loaded
MAX_DIFFERENCE = 2e-3       # the same rule as mastermind_fast.py: on numbers whose size is about 1 to 10
FASTER = 0.9                # the card plays when it needs less than 90 % of the processor's time
ROUNDS = 12                 # faster(): each side computes this many times, in turn
BUDGET_S = 25.0             # faster(): the whole comparison never lasts longer
EVERY, SAMPLES = 20, 12     # Live: one decision in 20 is kept, 12 of them decide (about the first minute of a battle)
WATCH, SLOWER = 40, 1.25    # Live: every 40 decisions on the card, it must stay under 125 % of the processor's time
OPTIONS = {"performance_preference": "high_performance", "device_filter": "gpu"}      # the PC's strongest card, never an NPU


def forced() -> bool:
    """For tests only: the card plays whenever it gives the same numbers, even when it is slower."""
    return os.environ.get("LIGHT_ONNX_CARD") == "force"


def _say(text: str) -> None:
    print(text, flush=True)


def card_session(path: Any, like: Any, threads: int) -> Any:
    """The same file on the card. `like` is the processor's session: a size it calls "batch" is always 1 here."""
    import onnxruntime as ort
    if "DmlExecutionProvider" not in ort.get_available_providers():
        raise RuntimeError("this ONNX Runtime has no DirectML")
    o = ort.SessionOptions()
    o.log_severity_level = 3
    o.enable_mem_pattern = False                             # both asked for by DirectML
    o.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    o.intra_op_num_threads, o.inter_op_num_threads = threads, 1      # for the few steps DirectML leaves to the processor
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")
    if any(d == "batch" for i in like.get_inputs() for d in i.shape):
        o.add_free_dimension_override_by_name("batch", 1)    # a known size: measured a quarter faster on the card
    sess = ort.InferenceSession(str(path), o, providers=[("DmlExecutionProvider", dict(OPTIONS)), "CPUExecutionProvider"])
    if sess.get_providers()[0] != "DmlExecutionProvider":
        raise RuntimeError("DirectML did not start on this PC's graphics card")
    return sess


def _names(sess: Any, names: Any) -> list[str]:
    return list(names) if names else [o.name for o in sess.get_outputs()]


def difference(a: list, b: list, names: Any = ()) -> float:
    """Largest difference between two lists of outputs. Whole numbers and yes/no must be the very same; "minus
    infinity" and the largest number a card can write are the same closed move.

    An output whose name ends with "_logp" holds the logarithm of each move's chance: it is compared as chances.
    Measured with CRYPtonite: a move with one chance in ten million is -16.2 on the processor and -17.6 on the card,
    which changes nothing, while the chances themselves agree to 0.0007."""
    import numpy as np
    worst = 0.0
    for i, (x, y) in enumerate(zip(a, b)):
        x, y = np.asarray(x), np.asarray(y)
        if x.shape != y.shape:
            return float("inf")
        if x.dtype.kind == "f":
            if bool((np.isnan(x) != np.isnan(y)).any()):
                return float("inf")
            big = float(np.finfo(np.float32).max)
            x, y = (np.nan_to_num(v.astype(np.float64), nan=0.0, posinf=big, neginf=-big) for v in (x, y))
            if i < len(names) and str(names[i]).endswith("_logp"):
                x, y = np.exp(np.minimum(x, 50.0)), np.exp(np.minimum(y, 50.0))
            gap = np.abs(x - y) - 1e-5 * np.maximum(np.abs(x), np.abs(y))
            worst = max(worst, float(gap.max()) if gap.size else 0.0)
        elif not np.array_equal(x, y):
            return float("inf")
    return worst


def _verdict(tag: str, card_ms: float, cpu_ms: float, where: str = "") -> bool:
    use = card_ms < cpu_ms * FASTER or forced()
    _say(f"[GPU] {tag}: graphics card {card_ms:.0f} ms, processor {cpu_ms:.0f} ms{where} -> "
         + ("the graphics card plays" if use else "the processor plays (it is faster on this PC)"))
    return use


class Card:
    """Stands where the processor's session was. The card computes; its first error gives every later decision to
    the processor's session, which was kept ready."""

    def __init__(self, card: Any, cpu: Any, tag: str) -> None:
        self._card, self._cpu, self._tag = card, cpu, tag

    @property
    def on_card(self) -> bool:
        return self._card is not None

    def run(self, names: Any, feeds: dict, *more: Any, **options: Any) -> list:
        card = self._card
        if card is not None:
            try:
                return card.run(names, feeds, *more, **options)
            except Exception as err:
                self._card = None
                _say(f"[WARN] the graphics card failed ({type(err).__name__}: {str(err)[:200]}) -> {self._tag} goes on with the processor")
        return self._cpu.run(names, feeds, *more, **options)

    def __getattr__(self, name: str) -> Any:                 # get_inputs, get_modelmeta...: the same file, the same answers
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._cpu, name)


class Live(Card):
    """For a model whose real inputs only exist in a battle. The processor plays. One decision in EVERY is kept with
    its answer and its time; after SAMPLES of them a thread gives the same inputs to the card, and the card takes over
    only when it gives the same numbers and is faster. On the card, every WATCH decisions are compared with the
    processor's time again: a card that got slower gives the model back to the processor for good."""

    def __init__(self, cpu: Any, path: Any, tag: str, threads: int) -> None:
        super().__init__(None, cpu, tag)
        self._path, self._threads = path, threads
        self._made: Any = None                   # the card's session, while it does not play
        self._state = "loading"                  # loading -> collecting -> comparing -> card / cpu
        self._n, self._kept, self._cpu_ms = 0, [], 0.0
        self._recent: collections.deque = collections.deque(maxlen=WATCH)
        threading.Thread(target=self._load, daemon=True, name="onnx-card-load").start()

    def _give_up(self, why: str) -> None:
        self._state, self._made, self._card, self._kept = "cpu", None, None, []
        _say(f"[GPU] {self._tag}: {why} -> the processor plays")

    def _load(self) -> None:
        try:
            self._made = card_session(self._path, self._cpu, self._threads)
            if forced():
                self._card, self._state = self._made, "card"
                _say(f"[GPU] {self._tag}: the graphics card plays (forced, not compared)")
            else:
                self._state = "collecting"
        except Exception as err:
            self._give_up(f"the graphics card could not be used ({type(err).__name__}: {str(err)[:200]})")

    def _compare(self) -> None:
        try:
            card, kept = self._made, self._kept
            worst = 0.0
            for names, feed, out, _ms in kept:               # the first use of the card is slow: not timed
                worst = max(worst, difference(out, card.run(names, feed), _names(self._cpu, names)))
            if not worst <= MAX_DIFFERENCE:
                return self._give_up(f"the graphics card gives other numbers than the processor (difference {worst:.4f})")
            took = []
            for names, feed, _out, _ms in kept:
                t = time.perf_counter()
                card.run(names, feed)
                took.append((time.perf_counter() - t) * 1000)
            self._cpu_ms = statistics.median(ms for *_x, ms in kept)
            if _verdict(self._tag, statistics.median(took), self._cpu_ms, " on this battle's decisions"):
                self._recent.clear()
                self._kept, self._card, self._state = [], card, "card"
            else:
                self._state, self._made, self._kept = "cpu", None, []
        except Exception as err:
            self._give_up(f"the graphics card could not be used ({type(err).__name__}: {str(err)[:200]})")

    def run(self, names: Any, feeds: dict, *more: Any, **options: Any) -> list:
        self._n += 1
        t = time.perf_counter()
        if self._card is not None:
            out = super().run(names, feeds, *more, **options)
            if self._card is None:                           # it failed just now: the processor answered
                self._state = "cpu"
            elif not forced():
                self._recent.append((time.perf_counter() - t) * 1000)
                if self._n % WATCH == 0 and len(self._recent) == WATCH and statistics.median(self._recent) > self._cpu_ms * SLOWER:
                    self._card, self._made, self._state = None, None, "cpu"
                    _say(f"[GPU] {self._tag}: the graphics card got slower than the processor "
                         f"({statistics.median(self._recent):.0f} ms against {self._cpu_ms:.0f} ms) -> the processor plays")
            return out
        out = self._cpu.run(names, feeds, *more, **options)
        if self._state == "collecting" and self._n % EVERY == 0 and not more and not options:
            self._kept.append((names, {k: v.copy() for k, v in feeds.items()}, out, (time.perf_counter() - t) * 1000))
            if len(self._kept) >= SAMPLES:
                self._state = "comparing"
                threading.Thread(target=self._compare, daemon=True, name="onnx-card-compare").start()
        return out


def faster(tag: str, cpu: Any, path: Any, threads: int, feeds: list | None = None) -> Any:
    """What plays this model: the processor's session `cpu` as it is, or something that stands in front of it.

    feeds: real inputs [(output names, {input name: array})] when the caller has some: the two are compared now.
    Without them the comparison is made during the battle, on its own decisions (Live)."""
    if not WANTED:
        return cpu
    if not feeds:
        return Live(cpu, path, tag, threads)
    try:
        card = card_session(path, cpu, threads)
        start = time.perf_counter()
        worst = 0.0
        for names, feed in feeds:                            # the first use of the card is slow: not timed
            worst = max(worst, difference(cpu.run(names, feed), card.run(names, feed), _names(cpu, names)))
        if not worst <= MAX_DIFFERENCE:
            _say(f"[GPU] {tag}: the graphics card gives other numbers than the processor (difference {worst:.4f}) -> the processor plays")
            return cpu
        took: tuple[list, list] = ([], [])
        for i in range(max(ROUNDS, len(feeds))):
            names, feed = feeds[i % len(feeds)]
            for side, sess in enumerate((cpu, card)):
                t = time.perf_counter()
                sess.run(names, feed)
                took[side].append((time.perf_counter() - t) * 1000)
            if time.perf_counter() - start > BUDGET_S and i >= 2:
                break
        return Card(card, cpu, tag) if _verdict(tag, statistics.median(took[1]), statistics.median(took[0])) else cpu
    except Exception as err:
        _say(f"[GPU] {tag}: the graphics card could not be used ({type(err).__name__}: {str(err)[:200]}) -> the processor plays")
        return cpu


class Recorder:
    """Stands in front of a session while a check runs, and keeps what it was asked: real inputs for faster()."""

    def __init__(self, sess: Any, keep: int = 16) -> None:
        self._sess, self._keep, self.feeds = sess, keep, []

    def run(self, names: Any, feeds: dict, *more: Any, **options: Any) -> list:
        if len(self.feeds) < self._keep:
            self.feeds.append((names, {k: v.copy() for k, v in feeds.items()}))
        return self._sess.run(names, feeds, *more, **options)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sess, name)
