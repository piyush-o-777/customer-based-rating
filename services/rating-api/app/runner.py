"""Container entrypoint cleaning stale worker files and starting Uvicorn."""

from __future__ import annotations

from pathlib import Path
import shutil

import uvicorn

from .config import settings


def main() -> None:
    metrics_dir = Path(settings.metrics_dir)
    if metrics_dir.exists():
        shutil.rmtree(metrics_dir, ignore_errors=True)
    metrics_dir.mkdir(parents=True, exist_ok=True)

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        workers=settings.uvicorn_workers,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
