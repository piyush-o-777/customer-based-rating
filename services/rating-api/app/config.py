"""Environment-driven configuration for FastAPI Customer Rating instances."""

from __future__ import annotations

from dataclasses import dataclass
import os
import socket


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = int(raw)
        return max(minimum, val)
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = float(raw)
        return max(minimum, val)
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class Settings:
    instance_id: str
    host: str
    port: int
    uvicorn_workers: int
    database_url: str
    db_pool_min_size: int
    db_pool_max_size: int
    db_pool_acquire_timeout_sec: float
    db_statement_timeout_ms: int
    rolling_window_sec: int
    max_customer_id: int
    max_agent_id: int
    initial_cpu_burn_ms: float
    log_sample_rate: float
    metrics_dir: str


def load_settings() -> Settings:
    pool_min = _env_int("DB_POOL_MIN_SIZE", 2, minimum=1)
    pool_max = max(pool_min, _env_int("DB_POOL_MAX_SIZE", 20, minimum=1))
    return Settings(
        instance_id=os.getenv("INSTANCE_ID", socket.gethostname()),
        host=os.getenv("HOST", "0.0.0.0"),
        port=_env_int("PORT", 8000, minimum=1),
        uvicorn_workers=_env_int("UVICORN_WORKERS", 1, minimum=1),
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql://sdl_user:sdl_password@postgres:5432/customer_ratings",
        ),
        db_pool_min_size=pool_min,
        db_pool_max_size=pool_max,
        db_pool_acquire_timeout_sec=_env_float("DB_POOL_ACQUIRE_TIMEOUT_SEC", 5.0, minimum=0.1),
        db_statement_timeout_ms=_env_int("DB_STATEMENT_TIMEOUT_MS", 5000, minimum=50),
        rolling_window_sec=_env_int("ROLLING_WINDOW_SEC", 30, minimum=5),
        max_customer_id=_env_int("MAX_CUSTOMER_ID", 1_000_000, minimum=1),
        max_agent_id=_env_int("MAX_AGENT_ID", 100_000, minimum=1),
        initial_cpu_burn_ms=_env_float("EXPERIMENTAL_CPU_BURN_MS", 0.0, minimum=0.0),
        log_sample_rate=min(1.0, _env_float("LOG_SAMPLE_RATE", 0.1, minimum=0.001)),
        metrics_dir=os.getenv("SDL_WORKER_METRICS_DIR", "/tmp/sdl_metrics"),
    )


settings = load_settings()
