"""Fine-grained monotonic clock for live timing.

On Windows with Python 3.12, ``time.monotonic`` and ``time.monotonic_ns`` only advance in 15.625 ms steps.
That is too coarse for stage timing and for pacing gesture waypoints a few milliseconds apart. ``now_ns``
reads the high-resolution performance counter, shifted once at import so its values stay on the same
scale as ``time.monotonic_ns``. Timestamps from older code that still uses ``time.monotonic_ns`` (screen
captures, tests) therefore stay comparable to within one coarse step.
"""
import time

_OFFSET_NS = time.monotonic_ns() - time.perf_counter_ns()


def now_ns() -> int:
    """High-resolution monotonic nanoseconds, on the same scale as ``time.monotonic_ns``."""
    return time.perf_counter_ns() + _OFFSET_NS


def now() -> float:
    """High-resolution seconds for measuring intervals only (start and end both from now()). This is the raw
    performance counter, not on the time.monotonic scale: never compare it with time.monotonic() values."""
    return time.perf_counter()
