"""Structured JSON logging and bounded sampled ring buffer for FastAPI instances."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import os
import random
import sys
from typing import Any


def utc_iso_ms() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


class SampledLogBuffer:
    """Bounded ring buffer keeping errors/events unconditionally and sampling 2xx requests."""

    def __init__(self, instance_id: str, max_entries: int = 200, sample_rate: float = 0.1) -> None:
        self.instance_id = instance_id
        self.sample_rate = sample_rate
        self._pid = os.getpid()
        self._seq = 0
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)

    def emit(
        self,
        *,
        event_type: str,
        message: str,
        request_id: str | None = None,
        http_method: str | None = None,
        http_status: int | None = None,
        processing_duration_ms: float | None = None,
        db_duration_ms: float | None = None,
        error_type: str | None = None,
        force: bool = False,
    ) -> None:
        is_error = bool(error_type) or (http_status is not None and http_status >= 400)
        if not force and not is_error and self.sample_rate < 1.0:
            if random.random() > self.sample_rate:
                return

        self._seq += 1
        entry: dict[str, Any] = {
            "id": f"{self.instance_id}-{self._pid}-{self._seq}",
            "timestamp": utc_iso_ms(),
            "source": "rating-api",
            "instance_id": self.instance_id,
            "pid": self._pid,
            "request_id": request_id,
            "event_type": event_type,
            "http_method": http_method,
            "http_status": http_status,
            "processing_duration_ms": (
                round(processing_duration_ms, 2) if processing_duration_ms is not None else None
            ),
            "db_duration_ms": round(db_duration_ms, 2) if db_duration_ms is not None else None,
            "error_type": error_type,
            "level": "ERROR" if is_error else "INFO",
            "message": message,
        }
        self._entries.append(entry)
        sys.stdout.write(json.dumps(entry, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def recent(self, limit: int = 80) -> list[dict[str, Any]]:
        items = list(self._entries)
        return items[-limit:]
