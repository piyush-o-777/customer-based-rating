"""Service-level unit tests for OpenLoopLoadEngine (all 5 modes, hot config, pause/resume, bounded concurrency)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
from types import ModuleType


def _load_package_module(pkg_dir: Path, pkg_alias: str, module_name: str) -> ModuleType:
    pkg_init = pkg_dir / "__init__.py"
    pkg_spec = importlib.util.spec_from_file_location(
        pkg_alias, pkg_init, submodule_search_locations=[str(pkg_dir)]
    )
    assert pkg_spec and pkg_spec.loader
    pkg_mod = importlib.util.module_from_spec(pkg_spec)
    sys.modules[pkg_alias] = pkg_mod
    pkg_spec.loader.exec_module(pkg_mod)

    for sub in ("histogram", module_name):
        sub_path = pkg_dir / f"{sub}.py"
        if sub_path.exists() and f"{pkg_alias}.{sub}" not in sys.modules:
            sub_spec = importlib.util.spec_from_file_location(f"{pkg_alias}.{sub}", sub_path)
            assert sub_spec and sub_spec.loader
            sub_mod = importlib.util.module_from_spec(sub_spec)
            sys.modules[f"{pkg_alias}.{sub}"] = sub_mod
            sub_spec.loader.exec_module(sub_mod)

    return sys.modules[f"{pkg_alias}.{module_name}"]


REPO_ROOT = Path(__file__).resolve().parents[2]
lg_engine_mod = _load_package_module(
    REPO_ROOT / "services" / "load-generator" / "app", "lg_app", "engine"
)
OpenLoopLoadEngine = lg_engine_mod.OpenLoopLoadEngine


def test_load_generator_all_five_modes_payload_and_rate_curves() -> None:
    eng = OpenLoopLoadEngine()

    # Mode 4: Hot Agent (100% sent to agent_id=777)
    eng._apply_config_dict({"mode": "hot_agent", "hot_agent_id": 777, "hot_agent_percentage": 100.0})
    for _ in range(25):
        p = eng._build_request_payload()
        assert p["agent_id"] == 777
        assert 1 <= p["rating"] <= 5

    # Mode 5: Duplicate Requests (100% exact replay)
    eng._apply_config_dict(
        {"mode": "duplicate", "duplicate_percentage": 100.0, "conflict_percentage": 0.0}
    )
    seen_ids = {item["request_id"] for item in eng._recent_payloads}
    replay = eng._build_request_payload()
    assert replay["request_id"] in seen_ids

    # Mode 2: Ramp Up rate progression
    eng.status = "RUNNING"
    eng._started_mono = 100.0
    eng._apply_config_dict(
        {
            "mode": "ramp_up",
            "ramp_start_rps": 100.0,
            "ramp_step_rps": 100.0,
            "ramp_step_interval_sec": 15.0,
            "ramp_max_rps": 500.0,
        }
    )
    eng.active_elapsed_sec = lambda: 32.0  # type: ignore[method-assign]
    # 2 full 15s steps -> 100 + 2*100 = 300 RPS
    assert eng.current_effective_target_rps() == 300.0

    # Mode 3: Spike Traffic curve
    eng._apply_config_dict(
        {
            "mode": "spike",
            "spike_base_rps": 100.0,
            "spike_base_duration_sec": 30.0,
            "spike_peak_rps": 2000.0,
            "spike_peak_duration_sec": 15.0,
        }
    )
    eng.active_elapsed_sec = lambda: 10.0  # type: ignore[method-assign]
    assert eng.current_effective_target_rps() == 100.0
    eng.active_elapsed_sec = lambda: 35.0  # type: ignore[method-assign]
    assert eng.current_effective_target_rps() == 2000.0
    eng.active_elapsed_sec = lambda: 50.0  # type: ignore[method-assign]
    assert eng.current_effective_target_rps() == 100.0


def test_load_generator_lifecycle_bounded_concurrency_and_reset() -> None:
    async def _run() -> None:
        eng = OpenLoopLoadEngine()
        dispatched_in_flight = 0
        peak_in_flight = 0

        async def _fake_exec(payload: dict[str, object]) -> None:
            nonlocal dispatched_in_flight, peak_in_flight
            dispatched_in_flight += 1
            peak_in_flight = max(peak_in_flight, dispatched_in_flight)
            eng.in_flight_requests += 1
            eng.total_dispatched += 1
            await asyncio.sleep(0.03)
            eng.total_completed += 1
            eng.total_successful += 1
            eng.total_created_201 += 1
            eng.http_2xx += 1
            eng.in_flight_requests -= 1
            dispatched_in_flight -= 1

        eng._execute_single_request = _fake_exec  # type: ignore[method-assign]

        await eng.start({"mode": "constant", "target_rps": 200.0, "max_concurrency": 6})
        await asyncio.sleep(0.25)

        # Bounded concurrency must never exceed max_concurrency=6
        assert peak_in_flight <= 6
        assert eng.total_scheduled > 0
        assert eng.total_dispatched > 0

        # Hot update rate while running
        snap = await eng.update_config({"target_rps": 300.0})
        assert snap["status"] == "RUNNING"
        assert snap["configured_target_rps"] == 300.0

        # Pause & Resume
        p_snap = await eng.pause()
        assert p_snap["status"] == "PAUSED"
        r_snap = await eng.resume()
        assert r_snap["status"] == "RUNNING"

        # Stop & Reset
        s_snap = await eng.stop()
        assert s_snap["status"] == "STOPPED"
        rst = await eng.reset_counters()
        assert rst["status"] == "IDLE"
        assert rst["total_scheduled"] == 0
        assert rst["total_completed"] == 0

    asyncio.run(_run())
