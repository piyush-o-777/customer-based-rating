# Implementation Plan — Customer Based Rating & System Design Lab

## Overview

This repository unifies two complementary engineering deliverables for the **Customer Support Agent Rating System**:

1. **Atlassian LLD / HLD Interview Reference & In-Memory Rating Engine (`in_memory_rating/` & `docs/system-design-interview.md`)**:
   - Thread-safe, concurrent in-memory rating engine supporting agent creation, customer rating submission and updates (latest-rating override per `(customer_id, agent_id)` with O(1) incremental average maintenance), idempotency keys, time-windowed ratings (`YYYY-MM`, `YYYY`, or custom rolling window), Top-K highest/lowest leaderboards with pagination, deterministic multi-key tie-breaking (`average_rating`, `rating_count`, `agent_id`), and strict validation exceptions.
2. **System Design Lab — Customer Rating Service (`services/`, `infrastructure/`, `frontend/`, `docker-compose.yml`)**:
   - Real locally hosted distributed systems laboratory with genuine Docker resource quotas, HAProxy HTTP load balancing and runtime registration, FastAPI + `asyncpg` rating replicas, PostgreSQL ACID transactions, open-loop `aiohttp` load generator with 5 traffic modes, isolated Docker Engine API infrastructure manager, real-time SSE numerical operations console, fault injection, automatic before/after scaling comparison, and deterministic guided learning mode.

---

## Phased Execution Plan

### Phase 1: Working FastAPI Rating Service, In-Memory LLD Engine & PostgreSQL
- Implement `in_memory_rating/` pure Python 3.12 thread-safe engine satisfying all LLD functional requirements.
- Create `infrastructure/postgres/init.sql` with `ratings` table (`BIGINT GENERATED ALWAYS AS IDENTITY`, `request_id UUID UNIQUE`, `CHECK (rating BETWEEN 1 AND 5)`, `idx_ratings_agent_id`).
- Implement `services/rating-api` (Python 3.12, FastAPI, Uvicorn, Pydantic v2, `asyncpg`):
  - `POST /api/v1/ratings` with strict validation, individual transaction commit, concurrency-safe idempotent replay (`201 CREATED`, `200 EXISTING` on exact retry, `409 CONFLICT` on payload mismatch), optional 9-stage trace headers, and optional toggleable CPU burn workload for CPU-bound experiments.
  - `GET /api/v1/ratings/{request_id}` and `GET /api/v1/agents/{agent_id}/ratings/summary`.
  - `GET /health/live`, `GET /health/ready`, and multi-worker-aggregated `GET /metrics` (rolling 30s latency histogram, DB pool stats, DB acquire/insert latencies, event loop lag, `X-Instance-ID` response header).

### Phase 2: Independent Open-Loop Load Generator with Runtime Configuration
- Implement `services/load-generator` (`asyncio` + `aiohttp` connection pool + FastAPI control server):
  - Monotonic open-loop arrival scheduler decoupled from response completion latency.
  - Bounded concurrency and bounded work queue; explicitly counts `dropped_scheduled` when saturated without spawning unbounded tasks or catch-up bursts.
  - All 5 modes: **Constant**, **Ramp Up**, **Spike**, **Hot Agent**, **Duplicate Requests**.
  - Hot runtime reconfiguration (`PATCH /config`), presets from `10` to `10,000` RPS, safety ceilings, rolling 30s end-to-end latency percentiles (`Avg`, `P50`, `P95`, `P99`, `Max`), per-instance `X-Instance-ID` distribution, and generator self-telemetry (CPU, RSS memory, scheduler lag, pool utilization).

### Phase 3: React Operations Dashboard with Real-Time Numerical Monitoring
- Implement `frontend/` (React 18, TypeScript, Vite, Tailwind CSS, Lucide React):
  - Dark operations console (`#0b0f17` background, monospace tabular metrics, zero charts/sparklines).
  - Live 1-second SSE updates (`EventSource`) across Sections A–G:
    - **Section A**: Experiment Control, Host resource bar, Bottleneck Hypothesis, Reset vs Confirmed DB Cleanup.
    - **Section B**: Load Generator live metrics & dynamic mode editor.
    - **Section C**: Interactive CSS/SVG Live Architecture Topology with click-to-inspect telemetry drawer.
    - **Section D**: Application Instances matrix/cards with 34 live metrics + Launch/Clone modals & lifecycle actions.
    - **Section E**: PostgreSQL storage vs runtime memory & catalog statistics + on-demand exact reconciliation.
    - **Section F**: Live 50-record Explorer + 9-stage Single-Request Lifecycle Tracer.
    - **Section G**: Batched ring-buffer Live Logs with side-by-side split view, filters, sampling rate, and download.

### Phase 4: Docker Resource Measurement & Instance Lifecycle Controls
- Implement `services/infrastructure-manager`:
  - Sole container mounting `/var/run/docker.sock` on internal network, authenticated via internal shared secret.
  - Strict allowlist restricting lifecycle controls (`create`, `start`, `stop`, `restart`, `kill`, `remove`, `logs`) to project-labelled containers (`com.sdl.project=customer-rating-lab`) using fixed image `sdl-rating-api:latest`.
  - Enforces actual Docker `NanoCpus`, `Memory`, `MemorySwap` (no-swap), `RestartPolicy=no`, log rotation, and `MAX_API_REPLICAS=5`.
  - Continuous non-blocking Docker stats collector computing true consumed CPU cores, CPU quota utilization %, throttling periods, RSS/working-set memory, OOM-kill flags, network RX/TX rates, and WSL2/Linux VM host resources.

### Phase 5: Dynamic HAProxy Registration & Horizontal Scaling
- Configure `infrastructure/haproxy/haproxy.cfg`:
  - Round-robin HTTP load balancing (`mode http`, `balance roundrobin`, `http-reuse safe`, `retries 0`, `option httpchk GET /health/ready`).
  - Pre-allocated server slots `api-1`..`api-10` managed dynamically via HAProxy Runtime TCP Socket (`haproxy:9999`) and monitored via `/stats;csv` (`haproxy:8404`) + UDP syslog streaming (`control-plane:5514`).
  - Seamless scale-out (Launch/Clone -> wait `/health/ready` -> enable in HAProxy) and graceful scale-in (`state drain` -> drain active sessions -> `state maint` -> stop/remove container) under active traffic.

### Phase 6: Failure Detection, Fault Injection & Recovery
- Deterministic bottleneck & failure engine in `services/control-plane` detecting CPU saturation/throttling, memory pressure, OOM kills, DB pool exhaustion, `502`/`503`/`504`, timeouts, slow queries, event loop lag, DB outages, generator saturation, and host overcommit.
- Manual fault injection controls for killing/stopping/restarting API instances, toggling controlled CPU burn, and stopping/restarting PostgreSQL while keeping monitoring & control plane alive.

### Phase 7: Automatic Before-and-After Scaling Comparison & Guided Learning Mode
- Automatic pre-scaling baseline window capture + post-warmup comparison window capture on every scaling action, calculating Throughput Improvement %, Latency Improvement %, Scaling Efficiency %, and low-traffic/rate-change warnings.
- Interactive 8-experiment Guided Learning Mode + expandable metric encyclopedia generating deterministic observations directly from live telemetry.

### Phase 8: Testing, Documentation & Startup Automation
- Comprehensive documentation (`docs/system-design-interview.md`, `docs/architecture.md`, `docs/metrics.md`, `docs/experiments.md`, `docs/troubleshooting.md`, `README.md`).
- Startup automation (`docker-compose.yml`, `.env.example`, `scripts/start.ps1`, `scripts/stop.ps1`, `scripts/reset.ps1`, `scripts/start.sh`, `scripts/stop.sh`).
- Unit, concurrency, integration, and end-to-end live Docker horizontal-scaling & fault-recovery smoke tests.
