"""Rolling latency histogram for global end-to-end load generator measurements."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time


def _build_bounds_ms() -> list[float]:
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
NUM_BUCKETS: int = len(BUCKET_BOUNDS_MS) + 1
_LOG_MIN = math.log(0.1)
_LOG_STEP = math.log((60_000.0 / 0.1) ** (1.0 / 127))


def bucket_index(value_ms: float) -> int:
    if value_ms <= 0.1:
        return 0
    if value_ms >= 60_000.0:
        return NUM_BUCKETS - 1
    idx = int((math.log(value_ms) - _LOG_MIN) / _LOG_STEP) + 1
    return max(0, min(NUM_BUCKETS - 1, idx))


@dataclass(slots=True)
class _Slice:
    sec: int
    counts: list[int]
    total_count: int = 0
    total_sum_ms: float = 0.0
    max_ms: float = 0.0


class RollingHistogram:
    def __init__(self, window_sec: int = 30) -> None:
        self.window_sec = max(5, window_sec)
        self._slices = [
            _Slice(sec=-1, counts=[0] * NUM_BUCKETS) for _ in range(self.window_sec)
        ]

    def reset(self) -> None:
        for sl in self._slices:
            sl.sec = -1
            sl.counts = [0] * NUM_BUCKETS
            sl.total_count = 0
            sl.total_sum_ms = 0.0
            sl.max_ms = 0.0

    def observe(self, value_ms: float) -> None:
        v = max(0.0, float(value_ms))
        now_sec = int(time.monotonic())
        sl = self._slices[now_sec % self.window_sec]
        if sl.sec != now_sec:
            sl.sec = now_sec
            sl.counts = [0] * NUM_BUCKETS
            sl.total_count = 0
            sl.total_sum_ms = 0.0
            sl.max_ms = 0.0
        sl.counts[bucket_index(v)] += 1
        sl.total_count += 1
        sl.total_sum_ms += v
        if v > sl.max_ms:
            sl.max_ms = v

    def summary(self) -> dict[str, float]:
        now_sec = int(time.monotonic())
        cutoff = now_sec - self.window_sec + 1
        merged = [0] * NUM_BUCKETS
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
                        merged[i] += c

        if total_count <= 0:
            return {
                "count": 0,
                "avg_ms": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "p99_ms": 0.0,
                "max_ms": 0.0,
            }

        def pct(q: float) -> float:
            target = math.ceil(q * total_count)
            running = 0
            for idx, c in enumerate(merged):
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
                    frac = (target - (running - c)) / c
                    return round(min(max_ms, low + frac * (high - low)), 2)
            return round(max_ms, 2)

        return {
            "count": total_count,
            "avg_ms": round(total_sum / total_count, 2),
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "p99_ms": pct(0.99),
            "max_ms": round(max_ms, 2),
        }
