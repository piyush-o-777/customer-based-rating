# Hands-On System Design Experiments Guide

Open **http://localhost:3000** after running `.\scripts\start.ps1` (or `docker compose up --build -d`) and run these experiments directly from the browser console.

---

## Experiment 1: Single-Request 9-Stage Lifecycle Baseline
1. Leave the Load Generator in `IDLE`.
2. Scroll to **Section F — Record Explorer** and click **Generate Single Request**.
3. Inspect the 9 measured stages:
   - UUID generation -> HAProxy dispatch -> FastAPI receipt (`api-1`) -> Pydantic validation -> `asyncpg` pool acquire -> SQL `INSERT` -> WAL `COMMIT` -> HTTP 201 response -> Direct PostgreSQL row verification.
4. **Takeaway**: Observe baseline service time $W_0$ (`~4–15 ms`) with zero queueing wait.

---

## Experiment 2: Discovering Single-Replica Saturation
1. In **Section B**, click preset **`100`** RPS and click **Start Experiment** in **Section A**.
2. Verify `Successful RPS ≈ 100`, `0%` errors, low `api-1` CPU quota %, and rising `Est. Live Records` in **Section E**.
3. Step traffic up while running: click **`500`** -> wait 10s -> **`1000`** -> **`2000`** (or enable **`15ms` Controlled CPU Burn** in **Section D** to watch pure CPU saturation even at `50–100 RPS`!).
4. Watch **Section D (`api-1`)**:
   - `CPU Quota` approaches **`100%`** (`0.50 / 0.50` cores).
   - `CFS Throttled` climbs above `0/s`.
   - `Loop Lag` and `In-Flight` climb, pushing `P95` and `P99` up sharply before `503` or `Timeout` errors appear.

---

## Experiment 3: Live Horizontal Scale-Out (`1 -> 2 -> 3` Replicas)
1. Keep the overloaded traffic running continuously.
2. In **Section D**, click **Launch New Instance** (or **Clone** on `api-1`) with `0.5 vCPU, 256 MiB, 1 worker, pool 20`.
3. Watch **Section C (Live Architecture)** and **Section D**:
   - `sdl-api-2` boots, passes `/health/ready`, and is dynamically registered into HAProxy via its runtime socket.
   - HAProxy immediately distributes HTTP requests ~50% / 50% across `api-1` and `api-2` (even over persistent `aiohttp` keep-alive connections thanks to `http-reuse safe`).
4. Wait ~14 seconds for the **Before & After Scaling Comparison** table (**`SCALE-CMP`**) to finalize and inspect:
   - `Throughput Improvement %`, `P95 Latency Improvement %`, and `Scaling Efficiency %`.
5. Launch `api-3`, then click **Drain** or **Remove** on `api-2` while traffic continues to observe graceful connection draining with zero dropped requests.

---

## Experiment 4: Idempotency Under Duplicate Retries (Mode 5)
1. Click **Stop**, **Reset Counters**, and (optionally) **DB Cleanup** (`DELETE_ALL_RATINGS`) for a clean count.
2. In **Section B**, select **`MODE 5 — Duplicate Requests`**, `Duplicate Replay = 50%`, `Target RPS = 250`, click **Apply**, then **Start Experiment** for 15 seconds.
3. Click **Stop**, then click **Exact DB Reconcile** in **Section E**.
4. **Takeaway**: `Total Successful (2xx)` equals `Committed (201) + Idempotent Replays (200)`, and PostgreSQL `exact_total_records == exact_unique_request_ids` (`0` duplicate rows). Next, set `409 Conflict (%) = 20%` to observe `HTTP 409 Conflict` detection when a client mutates a payload under an existing `request_id`!

---

## Experiment 5: Hot-Agent Traffic Skew (Mode 4)
1. Select **`MODE 4 — Hot Agent Skew`** (`Hot Agent ID = 100`, `Traffic Share = 90%`, `250 RPS`) -> **Apply** -> **Start**.
2. Filter **Section F Record Explorer** by `agent_id = 100`.
3. Query `http://localhost:8080/api/v1/agents/100/ratings/summary` to inspect real-time aggregated count and average rating for the hot agent.

---

## Experiment 6: Crash (`SIGKILL`) vs. Graceful Drain & Database Outage
1. With `api-1` and `api-2` serving `200 RPS`:
   - Click **Kill** (`SIGKILL`) on `api-2`. Observe `exit_code = 137`, brief `502`/`connection error` blip during HAProxy's `fall 2` (`~2s`) health-check window, and automatic failover of 100% traffic to `api-1`.
2. Click **Stop Lab Database** in **Section D**:
   - Notice the React console and Control Plane stay 100% operational!
   - `api-1` `/health/ready` transitions to `503 DB_UNAVAILABLE`; HAProxy marks backends down and returns `HTTP 503`.
3. Click **Start Lab Database**:
   - PostgreSQL recovers, `api-1` passes `/health/ready` automatically, and committed writes resume without restarting any API container!
