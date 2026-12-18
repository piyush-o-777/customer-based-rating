# Metrics Methodology & Exact Formulas

Every metric displayed in **System Design Lab — Customer Rating Service** is derived from real monotonic timers (`time.monotonic()`, `time.perf_counter()`), Linux cgroup accounting, HAProxy socket counters, and PostgreSQL system catalogs.

---

## 1. Request Throughput & Error Rates

All rates are computed over measured monotonic elapsed time $\Delta t = t_{\text{now}} - t_{\text{prev}}$ (nominally `1.0 s`):

$$\text{Actual Dispatched RPS} = \frac{\Delta \text{requests\_dispatched}}{\Delta t}$$

$$\text{Successful RPS} = \frac{\Delta \text{responses\_2xx}}{\Delta t}$$

$$\text{Committed Writes RPS} = \frac{\Delta \text{responses\_201\_created}}{\Delta t}$$

$$\text{Error Percentage} = \frac{\text{total\_failed\_completed}}{\text{total\_completed}} \times 100$$

### Open-Loop Distinction
1. **Configured Target RPS**: Arrival rate scheduled by the monotonic `10 ms` open-loop tick timer.
2. **Dropped Scheduled RPS**: Arrivals rejected at client admission control when `in_flight + queue_depth` hits the bounded capacity ceiling (preventing unbounded `asyncio.Task` memory explosion).
3. **Actual Dispatched RPS**: HTTP requests transmitted over `aiohttp` pooled connections to HAProxy.
4. **Completed RPS**: Responses (or client timeouts / socket errors) finished during the interval.
5. **Committed Writes RPS**: Requests returning `HTTP 201 Created` after `asyncpg` transaction `COMMIT`.

---

## 2. Container CPU, Throttling & Memory Utilization

Collected by `infrastructure-manager` from the Docker Engine API (`/containers/{id}/stats?stream=false&one-shot=true` and `/containers/{id}/json`):

$$\text{Consumed CPU Cores} = \frac{\Delta \text{cpu\_usage.total\_usage\_ns}}{\Delta t_{\text{monotonic}} \times 10^9}$$

$$\text{Docker Raw CPU \%} = \text{Consumed CPU Cores} \times 100$$

$$\text{CPU Quota Utilization \%} = \frac{\text{Consumed CPU Cores}}{\text{Allocated CPU Cores } (\text{NanoCpus} / 10^9)} \times 100$$

- **Example**: A FastAPI container limited to `0.5 vCPU` (`NanoCpus = 500,000,000`) consuming `0.5` cores reports **`50.0%` Docker Raw CPU** and **`100.0%` Allocated CPU Quota Utilization**.
- **CFS Throttling**: Read directly from `cpu_stats.throttling_data.throttled_periods` and `throttled_time`.
- **Working-Set Memory**:
  $$\text{Memory Usage} = \text{memory\_stats.usage} - \text{memory\_stats.stats.inactive\_file}$$
  $$\text{Memory Utilization \%} = \frac{\text{Memory Usage}}{\text{Effective Memory Limit}} \times 100$$

---

## 3. Rolling Window Latency Percentiles & Multi-Worker Aggregation

- Both `load-generator` and `rating-api` use a **30-second `RollingHistogram`** partitioned into thirty 1-second slices, each holding `129` log-spaced latency bins from `0.1 ms` to `60,000 ms`.
- **Global End-to-End Percentiles (`P50`, `P95`, `P99`)** are computed directly by `load-generator` across all end-to-end client round-trips — **never** by averaging per-instance percentiles.
- **Multi-Worker FastAPI Aggregation**: When `UVICORN_WORKERS > 1`, each worker PID atomically writes its histogram bin counts and pool statistics every `500 ms` to `/tmp/sdl_metrics/worker_<pid>.json`. Any worker serving `GET /metrics` sums the raw bin counts across all live workers before computing `P50`, `P95`, and `P99`.

---

## 4. Database Storage vs. Runtime Memory

- **Database Growth Rate**:
  $$\text{Disk Growth (MiB/s)} = \frac{\Delta \text{pg\_database\_size(current\_database())}}{1048576 \times \Delta t}$$
- **Live Record Visibility**: Reads `pg_stat_user_tables.n_tup_ins` and `n_live_tup` (labelled `est.`) every second to avoid `O(N)` full-table `COUNT(*)` scans under load.
- **Exact Reconciliation**: `POST /control/database/reconcile` executes `SELECT COUNT(*), COUNT(DISTINCT request_id) FROM ratings` on demand once traffic stops.

---

## 5. Before & After Horizontal Scaling Formulas

$$\text{Throughput Improvement \%} = \frac{\text{Throughput}_{\text{after}} - \text{Throughput}_{\text{before}}}{\text{Throughput}_{\text{before}}} \times 100$$

$$\text{Latency Improvement \%} = \frac{\text{Latency}_{\text{before}} - \text{Latency}_{\text{after}}}{\text{Latency}_{\text{before}}} \times 100$$

$$\text{Scaling Efficiency \%} = \frac{\text{Throughput}_{\text{after}} / \text{Throughput}_{\text{before}}}{\text{Instances}_{\text{after}} / \text{Instances}_{\text{before}}} \times 100$$
