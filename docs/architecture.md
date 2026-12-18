# System Design Lab — Customer Rating Service Architecture

## 1. Purpose & Design Philosophy

**System Design Lab — Customer Rating Service** is an authentic, zero-simulation distributed systems laboratory running locally on Docker Engine. Every HTTP request, connection pool wait, PostgreSQL WAL commit, CPU throttle period, and HAProxy backend health transition is measured from live kernel, cgroup, database catalog, and socket telemetry.

### Non-Negotiable Engineering Rules
- **Zero fake telemetry**: No synthetic CPU formulas, mocked latencies, or hardcoded capacity ceilings.
- **Survival under total API/DB failure**: The `control-plane`, `infrastructure-manager`, `load-generator`, and `frontend` remain responsive even if all `rating-api` containers crash or `postgres` is stopped.
- **Docker daemon isolation**: Only `infrastructure-manager` mounts `/var/run/docker.sock` on the internal Docker bridge network, protected by an internal bearer secret and a strict container label/image allowlist (`com.sdl.project=customer-rating-lab`, image `sdl-rating-api:latest`).
- **True open-loop load generation**: `load-generator` schedules request arrivals against `time.monotonic()` independently of server response times, exposing queue drops and scheduler lag explicitly rather than silently degenerating into closed-loop throttling.

---

## 2. Container Topology & Network Isolation

```mermaid
flowchart TB
    subgraph Browser["Developer Workstation (localhost)"]
        UI["React Operations Console\nhttp://localhost:3000"]
    end

    subgraph DockerNet["Internal Bridge Network: sdl-net"]
        FE["frontend (nginx / static + API proxy)"]
        CP["control-plane (FastAPI :8090)\nTelemetry Collector, Scaling, Faults, SSE"]
        IM["infrastructure-manager (FastAPI :8095)\nDocker Engine API Allowlist Controller"]
        LG["load-generator (FastAPI + aiohttp :8085)\nOpen-Loop Traffic Engine"]
        HP["haproxy (:8080 HTTP, :8404 Stats, :9999 Runtime Socket)\nRound-Robin Load Balancer"]
        API1["api-1 (FastAPI + Uvicorn + asyncpg :8000)\n0.5 vCPU | 256 MiB | No Auto-Restart"]
        APIN["api-2 .. api-5 (Dynamic Replicas :8000)\nConfigurable CPU / Mem / Workers / Pool"]
        PG[("postgres (PostgreSQL 16 :5432)\nratings table + unique(request_id) + idx(agent_id)")]
    end

    DockerSock[["Host /var/run/docker.sock\n(WSL2 Docker Linux VM)"]]

    UI <-->|"REST + 1Hz SSE"| FE
    FE <--> CP
    CP <-->|"X-Internal-Token"| IM
    IM <--> DockerSock
    CP <-->|"Control & 1s Metrics"| LG
    LG -->|"POST /api/v1/ratings"| HP
    CP -->|"Single-Request Lifecycle Trace"| HP
    CP <-->|"Runtime Socket :9999 & CSV Stats :8404"| HP
    HP -->|"UDP Syslog :5514"| CP
    HP -->|"Round-Robin + GET /health/ready"| API1
    HP -->|"Round-Robin + GET /health/ready"| APIN
    API1 -->|"asyncpg transaction commit"| PG
    APIN -->|"asyncpg transaction commit"| PG
    CP -->|"Catalog Telemetry (pg_stat_*)"| PG
```

---

## 3. Component Responsibilities

### 3.1 FastAPI Customer Rating Service (`services/rating-api`)
- Validates `POST /api/v1/ratings` payloads (`request_id: UUID`, `customer_id >= 1`, `agent_id >= 1`, `1 <= rating <= 5`).
- Executes an individual transaction via `asyncpg` pool (`min_size=2`, `max_size=20` default, configurable acquisition & statement timeouts).
- Uses concurrency-safe `INSERT ... ON CONFLICT (request_id) DO NOTHING RETURNING ...` followed by payload comparison on conflict:
  - New `request_id` -> **`201 Created`** (`status: "CREATED"`).
  - Existing `request_id` with identical `(customer_id, agent_id, rating)` -> **`200 OK`** (`status: "EXISTING"`).
  - Existing `request_id` with modified payload -> **`409 Conflict`**.
- Emits `X-Instance-ID` on every response and fine-grained stage timings (`X-Stage-*`) when `X-Trace-Lifecycle: true` is supplied.
- Writes per-worker atomic metric snapshots (`/tmp/sdl_metrics/worker_<pid>.json`) every `500 ms` so `GET /metrics` accurately merges counters, DB pool usage, and rolling 30-second histogram buckets across multiple Uvicorn worker processes without averaging percentiles.

### 3.2 HAProxy Load Balancer (`infrastructure/haproxy`)
- Configured in `mode http` with `balance roundrobin`, `http-reuse safe`, and `retries 0` (no automatic POST retries).
- Ensures persistent `aiohttp` keep-alive connections distribute individual HTTP requests evenly across all active replicas instead of pinning to a single TCP backend.
- Pre-allocates backend slots `api-1` through `api-10` with Docker DNS resolution (`127.0.0.11:53`) and `option httpchk GET /health/ready`.
- Dynamically adds replicas (`set server rating_api_nodes/api-N addr <ip> port 8000` -> `state ready`) and drains replicas (`state drain` -> `state maint`) via the HAProxy Runtime TCP API (`:9999`) with zero traffic interruption.

### 3.3 Open-Loop Load Generator (`services/load-generator`)
- Targets fixed internal endpoint `http://haproxy:8080/api/v1/ratings`.
- Runs a `10 ms` monotonic scheduler tick (`time.monotonic()`), capping per-tick delta to `50 ms` so temporary OS stalls record `scheduler_lag_ms` and missed ticks instead of unleashing uncontrolled catch-up bursts.
- Pushes scheduled arrivals into a bounded queue serviced by a bounded pool of `max_concurrency` worker coroutines sharing an `aiohttp.TCPConnector`. If in-flight requests saturate `max_concurrency` and the bounded queue fills, arrivals are recorded as `dropped_scheduled`.
- Supports 5 live-switchable modes: **Constant**, **Ramp Up**, **Spike**, **Hot Agent**, and **Duplicate Requests**.
- Maintains a 30-second rolling log-linear latency histogram (1-second slices) for accurate global `Avg`, `P50`, `P95`, `P99`, and `Max` latencies.

### 3.4 Isolated Infrastructure Manager (`services/infrastructure-manager`)
- Connects to `/var/run/docker.sock` via `aiohttp` Unix domain socket client.
- Streams real-time Docker container stats (`/containers/{id}/stats?stream=true`) for all project-labelled containers, computing:
  - Raw consumed CPU cores: `Δcpu_total_usage_ns / Δmonotonic_ns`
  - Allocated CPU quota utilization: `(consumed_cores / allocated_cores) * 100`
  - Linux CFS CPU throttling (`throttled_periods`, `throttled_time_ns`)
  - Working-set memory (`usage - inactive_file`), memory limit, `OOMKilled`, `ExitCode`, `RestartCount`, and network `rx_bytes/sec` & `tx_bytes/sec`.
- Queries Docker `/info` (`NCPU`, `MemTotal`, `OperatingSystem`, `KernelVersion`) to detect **Docker Desktop WSL2 Linux VM** vs native Linux host and expose overcommit ratios when summed container limits exceed host resources.

### 3.5 Control Plane (`services/control-plane`)
- Polls all subsystems at `1 Hz`, stores bounded ring buffers of sampled logs + infrastructure events, runs the **Evidence-Based Bottleneck & Failure Detector**, manages **Automatic Before/After Scaling Snapshots**, executes the **9-Stage Single Request Lifecycle Tracer**, and broadcasts batched `1 Hz` SSE payloads to the React Operations Console.
