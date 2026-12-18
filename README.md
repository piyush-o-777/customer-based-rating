# Customer Based Rating & System Design Lab — Customer Rating Service

A complete, zero-simulation **System Design & Low-Level Design (LLD) engineering repository** for the **Customer Support Agent Rating System**:

1. **Atlassian LLD / HLD System Design Reference & Thread-Safe In-Memory Engine**
   - Full interview documentation in [`docs/system-design-interview.md`](docs/system-design-interview.md): Problem Statement, Clarifying Q&As, Missed Edge-Case Questions, Scope & Assumptions, Functional & Non-Functional Requirements, Back-of-the-Envelope Capacity Math (`100k` agents, `10k` avg / `100k` peak RPS, `1:9` R:W ratio, `450 KB/s` storage growth), Entities, Mermaid Class & Sequence Diagrams, API Contracts, Architecture, and Engineering Trade-Offs.
   - Production-grade thread-safe Python 3.12 **In-Memory Rating Engine** in [`in_memory_rating/`](in_memory_rating/engine.py) with per-agent fine-grained locking, latest-rating customer override, `O(1)` incremental updates, deterministic 3-key tie-breaking (`average_rating`, `rating_count`, `agent_id`), `O(N log K)` Top-K highest/lowest leaderboards, pagination, `YYYY-MM` / `YYYY` / date-range time-windowed aggregations, and UUID idempotency.
2. **System Design Lab — Customer Rating Service (Real Docker Distributed Lab)**
   - Locally hosted, fully runnable distributed environment with **real HTTP traffic**, **HAProxy round-robin load balancing & dynamic runtime socket registration**, **stateless FastAPI + `asyncpg` replicas with enforced Docker cgroup CPU/RAM limits**, **PostgreSQL 16 ACID transaction commits**, **open-loop `aiohttp` load generator (5 modes)**, **isolated Docker Engine API controller**, and a **dark-themed 1Hz SSE React Operations Console** (`http://localhost:3000`).

---

## Quick Start (Windows PowerShell & Docker Desktop)

```powershell
# Single-command startup with prerequisite & readiness checks:
.\scripts\start.ps1

# Or directly with Docker Compose:
docker compose up --build -d
```

Once ready, open the **Operations Console**:
- **React Dashboard**: http://localhost:3000
- **HAProxy Load Balancer**: http://localhost:8080/api/v1/ratings
- **Control Plane API**: http://localhost:8090/control/status

### Stop / Full Reset
```powershell
# Stop containers (cleans dynamic api-2..N replicas, preserves PostgreSQL volume):
.\scripts\stop.ps1

# Full reset (removes all containers AND wipes PostgreSQL volume):
.\scripts\reset.ps1
```

Linux / macOS / Git Bash equivalents: `./scripts/start.sh` and `./scripts/stop.sh`.

---

## Architecture & Repository Layout

```text
customer-based-rating/
├── in_memory_rating/               # Atlassian LLD thread-safe in-memory rating engine
├── frontend/                       # React + TypeScript + Vite + Tailwind dark ops console (SSE 1Hz)
├── services/
│   ├── rating-api/                 # Python 3.12 + FastAPI + Uvicorn + asyncpg rating service
│   ├── load-generator/             # Open-loop monotonic aiohttp traffic engine (5 modes)
│   ├── control-plane/              # Telemetry aggregator, HAProxy scaler, fault injector, tracer
│   └── infrastructure-manager/     # Isolated Docker Engine API controller (strict label allowlist)
├── infrastructure/
│   ├── haproxy/                    # HAProxy 2.9 round-robin LB, /health/ready checks & runtime API
│   └── postgres/                   # PostgreSQL 16 schema (UUID unique constraint + agent_id index)
├── scripts/                        # start.ps1, stop.ps1, reset.ps1, start.sh, stop.sh
├── tests/                          # Unit, concurrency, API integration, and live Docker smoke tests
├── docs/
│   ├── system-design-interview.md  # Complete LLD/HLD interview Q&A, math, diagrams & trade-offs
│   ├── implementation-plan.md      # 8-phase engineering implementation plan
│   ├── architecture.md             # Container & network topology deep dive
│   ├── metrics.md                  # Exact mathematical formulas & histogram methodology
│   ├── experiments.md              # Step-by-step guided scaling & failure experiments
│   └── troubleshooting.md          # Windows WSL2 Docker Desktop & operational troubleshooting
├── docker-compose.yml
└── .env.example
```

---

## Key Capabilities

- **Genuine Resource Saturation**: Default API containers enforce `0.5 vCPU`, `256 MiB RAM`, `0 swap`, `restart: no`, `1 Uvicorn worker`, and `asyncpg` pool `2..20` so saturation, CFS CPU throttling, event loop lag, and pool exhaustion are reproducible on any developer laptop.
- **5 Real-Time Open-Loop Traffic Modes**: Constant, Ramp Up, Spike, Hot Agent (`90%` skew), and Duplicate Requests (idempotency verification).
- **Live Horizontal Scaling Without Stopping Traffic**: Launch or clone replicas (`api-2`..`api-5`) while traffic is active; wait for `/health/ready`, register dynamically via HAProxy's runtime socket, and inspect automatic **Before & After Scaling Efficiency** comparisons.
- **9-Stage Single-Request Lifecycle Tracer**: Trace a single request end-to-end from generation through HAProxy, validation, pool acquisition, SQL execution, WAL commit, and direct PostgreSQL row verification.
- **Fault Injection & Guided Learning Mode**: Inject `SIGKILL` container crashes, graceful drains, controlled CPU burn, and PostgreSQL outages while monitoring & control services stay 100% live.

---

## Running Tests Locally

```powershell
# Run unit, concurrency, and API tests:
pytest -v tests/unit

# Run live end-to-end Docker stack integration & horizontal scaling smoke tests (with stack running):
pytest -v tests/integration tests/load
```
