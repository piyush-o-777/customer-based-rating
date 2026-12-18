"""Bounded rolling-window latency histogram with mergeable log-linear buckets.

Uses fixed upper-bound bins (in milliseconds) across 1-second monotonic slices.
Allows exact merging across multiple Uvicorn worker processes without averaging
percentiles, while maintaining O(1) constant memory regardless of request rate.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time


def _build_bounds_ms() -> list[float]:
    # 128 log-spaced boundaries from 0.1 ms to 60,000 ms (60 seconds)
    bounds: list[float] = []
    min_val = 0.1
    max_val = 60_000.0
    steps = 128
    ratio = (max_val / min_val) ** (1.0 / (steps - 1))
    val = min_val
    for _ in range(steps):
        bounds.append(round(val, 4))
        val *= ratio
    return bounds


BUCKET_BOUNDS_MS: list[float] = _build_bounds_ms()
NUM_BUCKETS: int = len(BUCKET_BOUNDS_MS) + 1  # +1 overflow bucket
_LOG_MIN = math.log(0.1)
_LOG_STEP = math.log((60_000.0 / 0.1) ** (1.0 / 127))


def bucket_index(value_ms: float) -> int:
    if value_ms <= 0.1:
        return 0
    if value_ms >= 60_000.0:
        return NUM_BUCKETS - 1
    idx = int((math.log(value_ms) - _LOG_MIN) / _LOG_STEP) + 1
    if idx < 0:
        return 0
    if idx >= NUM_BUCKETS:
        return NUM_BUCKETS - 1
    return idx


@dataclass(slots=True)
class _SecondSlice:
    sec: int
    counts: list[int]
    total_count: int = 0
    total_sum_ms: float = 0.0
    max_ms: float = 0.0


class RollingHistogram:
    """Constant-memory rolling latency histogram over `window_sec` 1-second slices."""

    def __init__(self, window_sec: int = 30) -> None:
        self.window_sec = max(5, window_sec)
        self._slices: list[_SecondSlice] = [
            _SecondSlice(sec=-1, counts=[0] * NUM_BUCKETS)
            for _ in range(self.window_sec)
        ]

    def _get_slice(self, now_sec: int) -> _SecondSlice:
        slot = now_sec % self.window_sec
        sl = self._slices[slot]
        if sl.sec != now_sec:
            sl.sec = now_sec
            sl.counts = [0] * NUM_BUCKETS
            sl.total_count = 0
            sl.total_sum_ms = 0.0
            sl.max_ms = 0.0
        return sl

    def observe(self, value_ms: float, now_mono: float | None = None) -> None:
        v = max(0.0, float(value_ms))
        now_sec = int(now_mono if now_mono is not None else time.monotonic())
        sl = self._get_slice(now_sec)
        sl.counts[bucket_index(v)] += 1
        sl.total_count += 1
        sl.total_sum_ms += v
        if v > sl.max_ms:
            sl.max_ms = v

    def export_window(self, now_mono: float | None = None) -> dict[str, object]:
        now_sec = int(now_mono if now_mono is not None else time.monotonic())
        cutoff = now_sec - self.window_sec + 1
        merged_counts = [0] * NUM_BUCKETS
        total_count = 0
        total_sum = 0.0
        max_ms = 0.0
        for sl in self._slices:
            if sl.sec >= cutoff and sl.total_count > 0:
                total_count += sl.total_count
                total_sum += sl.total_sum_ms
                if sl.max_ms > max_ms:
                    max_ms = sl.max_ms
                for i, c in enumerate(sl.counts):
                    if c:
                        merged_counts[i] += c
        return {
            "counts": merged_counts,
            "total_count": total_count,
            "total_sum_ms": total_sum,
            "max_ms": max_ms,
        }

    def summary(self, now_mono: float | None = None) -> dict[str, float]:
        snap = self.export_window(now_mono)
        return summarize_histogram(
            counts=snap["counts"],  # type: ignore[arg-type]
            total_count=int(snap["total_count"]),  # type: ignore[arg-type]
            total_sum_ms=float(snap["total_sum_ms"]),  # type: ignore[arg-type]
            max_ms=float(snap["max_ms"]),  # type: ignore[arg-type]
        )


def summarize_histogram(
    *,
    counts: list[int],
    total_count: int,
    total_sum_ms: float,
    max_ms: float,
) -> dict[str, float]:
    if total_count <= 0:
        return {
            "count": 0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
            "max_ms": 0.0,
        }

    def percentile(q: float) -> float:
        target = math.ceil(q * total_count)
        running = 0
        for idx, c in enumerate(counts):
            if c <= 0:
                continue
            running += c
            if running >= target:
                if idx == 0:
                    return round(min(max_ms, BUCKET_BOUNDS_MS[0]), 2)
                if idx >= len(BUCKET_BOUNDS_MS):
                    return round(max_ms, 2)
                low = BUCKET_BOUNDS_MS[idx - 1]
                high = BUCKET_BOUNDS_MS[idx]
                prev_running = running - c
                frac = (target - prev_running) / c
                est = low + frac * (high - low)
                return round(min(max_ms, est), 2)
        return round(max_ms, 2)

    return {
        "count": total_count,
        "avg_ms": round(total_sum_ms / total_count, 2),
        "p50_ms": percentile(0.50),
        "p95_ms": percentile(0.95),
        "p99_ms": percentile(0.99),
        "max_ms": round(max_ms, 2),
    }
