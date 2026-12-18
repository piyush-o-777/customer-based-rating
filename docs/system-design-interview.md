# Customer Support Agent Rating System — Interview Design Guide (LLD & HLD)

> **Context**: Atlassian Customer Support Agent Rating System — complete Low-Level Design (in-memory system) and High-Level Distributed System Design reference covering every clarifying question, missed edge case, capacity calculation, entity model, class diagram, execution flow, API contract, architecture component, and engineering trade-off.

---

## 1. Problem Statement

Atlassian has a customer support department where support agents assist customers in resolving their issues. After interacting with an agent, a customer can provide a rating between **1 and 5**.

Design and implement an **in-memory system** (and evolve it into a production distributed service) that supports:
1. Accepting a rating for a support agent.
2. Retrieving all support agents along with their average ratings, sorted from highest to lowest (plus Top-K, tie-breaking, pagination, and time-windowed aggregations).

---

## 2. Clarifying Questions & Answers

| # | Question | Design Decision & Rationale |
|---|----------|-----------------------------|
| **1** | **Can a customer rate multiple agents?** | **Yes.** A customer interacts with different support agents across separate support tickets. Ratings are scoped per `(customer_id, agent_id)` pair (or per unique ticket/request interaction in event-log mode). |
| **2** | **Can a customer rate the same agent multiple times? If so, how is the final rating calculated (historical average vs. latest rating)?** | **Supported in both modes (configurable, defaulting to Latest-Override in LLD and Append-Event in HLD):**<br>- **In-Memory LLD (`in_memory_rating`)**: Uses **Latest Rating Override** per `(customer_id, agent_id)` by default (preventing a single customer from spamming 100 ratings to skew an agent's score), while also supporting append/ticket-based mode. Updating an existing customer's rating adjusts `rating_sum += (new - old)` in `O(1)` time without changing `rating_count`.<br>- **Distributed Lab (`rating-api`)**: Each logical support interaction carries a unique `request_id` (UUID) stored durably as an immutable rating event, with strict idempotency per `request_id`. |
| **3** | **Will individual ratings only be whole numbers, or can they be decimals?** | **Whole numbers (integers `1, 2, 3, 4, 5`) only.** Half-stars or arbitrary floats are rejected with a `ValidationError` / `HTTP 422`. Storing integers avoids IEEE-754 floating-point drift during incremental sum updates! |
| **4** | **Should the average rating be returned as a whole number or a decimal?** | **Decimal (floating-point rounded to 2 or 4 decimal places for display, e.g., `4.67`, computed from exact integer `rating_sum / rating_count`).** Never store running float averages; always store integer `rating_sum` and integer `rating_count` so repeated updates never accumulate floating-point precision loss. |
| **5** | **What is the scale of agents present in the system?** | **100,000 support agents** (`agent_id` `1..100,000`), and up to **1,000,000 active customers** (`customer_id` `1..1,000,000`). |
| **6** | **At what rate are incoming rating requests arriving?** | **Average 10,000 RPS total** with a **1:9 Read-to-Write ratio** (`~9,000 writes/sec` and `~1,000 reads/sec`), totaling **~100 million requests/day** (accounting for diurnal peaks). |
| **7** | **What are the peak traffic and concurrency assumptions?** | **10x peak multiplier = 100,000 RPS peak** (`90,000 writes/sec`, `10,000 reads/sec`), with hundreds of concurrent threads/coroutines updating popular ("hot") agents simultaneously. |

---

## 3. Questions Often Missed in Interviews (Edge Cases Solved)

| # | Missed Question | Concrete Engineering Solution |
|---|-----------------|-------------------------------|
| **1** | **How should we handle identical average ratings (tie-breaking)?** | Deterministic 3-key comparator:<br>1. **Primary**: `average_rating` (`DESC` for highest, `ASC` for lowest; exact rational comparison or `round(sum/count, 6)`).<br>2. **Secondary**: `rating_count` (`DESC` — an agent with `4.8` across `500` ratings ranks higher than `4.8` across `5` ratings).<br>3. **Tertiary**: `agent_id` (`ASC` — guarantees total ordering and stable pagination). |
| **2** | **Should agents without any ratings appear in the leaderboard?** | **Excluded by default** (`include_unrated=False`), because an unrated agent (`0` ratings) does not have a meaningful `0.0` score (which would unfairly rank below a `1.0`-rated agent in `lowest` queries!). An explicit flag `include_unrated=True` places unrated agents at the bottom with `average_rating=0.0, rating_count=0`. |
| **3** | **Should we return all 100k agents, or support Top-K and pagination?** | **Support all three**:<br>- `get_all_ratings()` for the core prompt requirement.<br>- `get_top_k(k, order="highest" \| "lowest")` using `heapq.nsmallest` (`O(N log K)` instead of `O(N log N)` full sort when `K << N`, or `O(K)` over maintained sorted index).<br>- Cursor/offset pagination (`offset`, `limit`) for UI/API consumers so responses stay `< 200 ms` without serializing 100k objects on every call. |
| **4** | **Can a customer override or delete a previously submitted rating?** | **Yes.** `add_or_update_rating(customer_id, agent_id, rating)` atomically replaces the customer's prior score (`rating_sum += new_rating - old_rating`), and `delete_rating(customer_id, agent_id)` removes it (`rating_sum -= old_rating`, `rating_count -= 1`), updating both global and time-window buckets atomically. |
| **5** | **Should we support time-windowed average rating calculation (monthly, yearly, rolling days)?** | **Yes.** Maintain pre-aggregated time buckets per agent (`YYYY-MM` monthly buckets and `YYYY-MM-DD` daily buckets). Monthly (`2026-12`), yearly (`2026`), or rolling last-N-days queries simply sum the matching buckets for each agent in `O(B)` (`B <= 12` months or `30` days) rather than scanning millions of raw events! |
| **6** | **How should invalid ratings be handled (and should offending requests be recorded)?** | Raise a typed `InvalidRatingError` (HTTP `422 Unprocessable Entity`) immediately before mutating any state. Log a structured validation failure event (`event="invalid_rating_rejected"`, `customer_id`, `agent_id`, `attempted_rating`) to an audit/metrics counter so abuse or buggy clients trigger observability alarms without polluting primary storage. |
| **7** | **Are agents pre-registered in the system? What happens if an unknown `agent_id` is rated?** | **Configurable strict mode (`require_registered_agent=True` by default in LLD)**:<br>- Agents are pre-created via `create_agent()` / `create_agents_bulk()`.<br>- Rating an unregistered `agent_id` raises `AgentNotFoundError` (HTTP `404`).<br>- Can optionally be initialized with `auto_create_agents=True` for frictionless ingestion benchmarks. |
| **8** | **Should duplicate network retries be handled idempotently?** | **Yes.** Every write accepts an optional `request_id` (UUID).<br>- Same `request_id` + identical `(customer_id, agent_id, rating)` -> returns existing result without double-counting.<br>- Same `request_id` + mutated payload -> raises `IdempotencyConflictError` (HTTP `409 Conflict`). |

---

## 4. Scope & Assumptions

- **Domain Scale**: `100,000` registered support agents; `1,000,000` active customers.
- **Valid Rating Domain**: Integer values `{1, 2, 3, 4, 5}` inclusive.
- **Time Synchronization**: Timestamps are normalized to UTC (`datetime.now(timezone.utc)`).
- **In-Memory Scope (LLD)**: Single-process, multi-threaded Python service with striped per-agent locking (`RLock` per agent shard) + thread-safe leaderboard snapshot reads.
- **Distributed Scope (HLD / System Design Lab)**: Multi-container stateless FastAPI tier behind HAProxy backed by durable PostgreSQL ACID storage, allowing empirical observation of connection pooling, CPU quotas, tail latency, and horizontal scaling.

---

## 5. Functional Requirements

### User Capabilities
1. **Create Agent(s)**: Register a single agent (`agent_id`, `name`) or bulk-register thousands of agents.
2. **Add Customer Rating**: Submit a `1..5` rating from `customer_id` for `agent_id` (with optional `request_id` and `timestamp`).
3. **Update / Override Rating**: Re-rating the same `agent_id` by the same `customer_id` updates the stored rating to the latest value without inflating `rating_count`.
4. **Get Agent Summary**: Retrieve `average_rating` and unique `rating_count` for a specific `agent_id`.
5. **Get All Ratings**: Retrieve all rated agents sorted from highest to lowest average rating.
6. **Get Top-K Ratings**: Retrieve Top `K` agents with **highest** or **lowest** average ratings (with optional pagination `offset`, `limit`).
7. **Get Windowed Ratings**: Retrieve Top-K or all agent averages scoped to a specific month (`YYYY-MM`), year (`YYYY`), or custom `[start_time, end_time]` window.

### System Guarantees
1. Reject invalid ratings (`< 1`, `> 5`, non-integer, `bool`) with `InvalidRatingError`.
2. Reject unknown agents (when `require_registered_agent=True`) with `AgentNotFoundError`.
3. Reject conflicting idempotency key reuse with `IdempotencyConflictError`.
4. Sort deterministically by `(average_rating, rating_count, agent_id)` according to requested direction (`highest` vs `lowest`).
5. Guarantee thread-safe / coroutine-safe concurrent updates to the same hot agent with zero lost updates or torn reads (`rating_sum` and `rating_count` always remain consistent).

---

## 6. Non-Functional Requirements & Capacity Estimation

### Traffic & Storage Back-of-the-Envelope Math

| Parameter | Calculation | Value |
|-----------|-------------|-------|
| **Total Support Agents** | Given | `100,000` agents |
| **Average Total RPS** | Given | `10,000` req/sec |
| **Peak Multiplier & Peak RPS** | `10x` average | `100,000` req/sec |
| **Read : Write Ratio** | `1 : 9` (10% reads, 90% writes) | `1,000` reads/sec, `9,000` writes/sec (Peak: `10k` R / `90k` W) |
| **Daily Request Volume** | `~10,000 RPS × 86,400 s` (rounded w/ peaks) | `~100M – 864M` requests/day |
| **Raw Event Record Size** | `id(8B) + uuid(16B) + cust(8B) + agent(8B) + rating(2B) + ts(8B)` | `50 bytes` logical payload (~110 B with Postgres tuple/index overhead) |
| **Write Bandwidth / Storage Growth** | `9,000 writes/sec × 50 B` | **`450 KB/sec`** (`~27 MB/min`, `~1.62 GB/hr`, **`~38.88 GB/day`** logical) |
| **In-Memory Agent Aggregate Footprint** | `100,000 agents × ~128 B` (`sum`, `count`, lock ref, metadata) | **`~12.8 MB` RAM** (fits effortlessly in L3 cache / single-node memory!) |
| **In-Memory Monthly Window Buckets** | `100,000 agents × 12 months × ~64 B` | **`~76.8 MB` RAM/year** |
| **In-Memory Customer-Agent Override Map** | `50M unique (customer, agent) pairs × ~32 B` | **`~1.6 GB` RAM** |

### Quality Attributes (SLAs)
- **Consistency**: Strong consistency for per-agent `(rating_sum, rating_count)` updates and idempotency checks; real-time or near-real-time consistency for Top-K leaderboards.
- **Availability**: `99.99%` availability for rating ingestion (`POST /ratings` horizontal stateless replicas behind HAProxy health checks).
- **Reliability**: Exact integer arithmetic (`rating_sum`, `rating_count`) preventing floating-point drift; zero duplicate counting under network retries.
- **Performance Targets**:
  - Rating Write (`POST /ratings`): **P95 < 100 ms**
  - Top-K Leaderboard / Summary Read (`GET /top-k`): **P95 < 200 ms**
  - Target steady-state CPU utilization: **<= 70%** (leaving 30% headroom for bursts).
- **Durability**: ACID transaction commit (`HTTP 201` returned strictly *after* PostgreSQL WAL commit in production mode).
- **Observability**: Structured JSON logs with `request_id` / `correlation_id`, rolling P50/P95/P99 histograms, DB pool saturation metrics, and threshold alarms.

---

## 7. Entities & Data Models

1. **`Agent`**:
   - `agent_id: int` (Primary Identifier)
   - `name: str`
   - `created_at: datetime`
2. **`CustomerRatingRecord`** (Latest state per `(customer_id, agent_id)` in LLD / Immutable row per `request_id` in PostgreSQL):
   - `request_id: UUID`
   - `customer_id: int`
   - `agent_id: int`
   - `rating: int` (`1..5`)
   - `updated_at: datetime`
3. **`WindowBucket`** (Time-bucketed aggregate per `(agent_id, bucket_key)` e.g., `"2026-12"` or `"2026-12-17"`):
   - `rating_sum: int`
   - `rating_count: int`
4. **`AgentAggregateStats`** (In-memory aggregate per `agent_id`):
   - `agent_id: int`
   - `rating_sum: int`
   - `rating_count: int`
   - `customer_ratings: dict[int, tuple[int, str, str]]` (`customer_id -> (rating, month_key, day_key)`)
   - `monthly_buckets: dict[str, WindowBucket]`
   - `daily_buckets: dict[str, WindowBucket]`
5. **`IdempotencyRecord`**:
   - `request_id: UUID`
   - `payload_fingerprint: tuple[int, int, int]` (`customer_id, agent_id, rating`)
   - `response_snapshot: RatingResult`

---

## 8. Class Diagram (In-Memory LLD Engine)

```mermaid
classDiagram
    class RatingOrder {
        <<enumeration>>
        HIGHEST
        LOWEST
    }

    class Agent {
        +int agent_id
        +str name
        +datetime created_at
    }

    class WindowBucket {
        +int rating_sum
        +int rating_count
        +average() float
    }

    class AgentRatingState {
        +Agent agent
        +int rating_sum
        +int rating_count
        +dict customer_ratings
        +dict monthly_buckets
        +dict daily_buckets
        +RLock lock
        +average_rating() float
    }

    class AgentLeaderboardEntry {
        +int agent_id
        +str agent_name
        +float average_rating
        +int rating_count
    }

    class InMemoryRatingService {
        -int num_shards
        -list~RLock~ shard_locks
        -dict~int, AgentRatingState~ agents
        -dict~str, IdempotencyRecord~ idempotency_store
        -int invalid_rating_count
        +create_agent(agent_id: int, name: str) Agent
        +create_agents_bulk(agents: list) int
        +submit_rating(customer_id: int, agent_id: int, rating: int, request_id: str, timestamp: datetime) RatingReceipt
        +delete_rating(customer_id: int, agent_id: int) bool
        +get_agent_summary(agent_id: int) AgentLeaderboardEntry
        +get_all_ratings(order: RatingOrder, include_unrated: bool) list~AgentLeaderboardEntry~
        +get_top_k(k: int, order: RatingOrder, offset: int, include_unrated: bool) list~AgentLeaderboardEntry~
        +get_ratings_in_window(window_key: str, k: int, order: RatingOrder) list~AgentLeaderboardEntry~
    }

    InMemoryRatingService "1" *-- "many" AgentRatingState : manages
    AgentRatingState "1" *-- "1" Agent : describes
    AgentRatingState "1" *-- "many" WindowBucket : aggregates
    InMemoryRatingService ..> AgentLeaderboardEntry : produces
    InMemoryRatingService ..> RatingOrder : sorts by
```

---

## 9. Core Execution Flows

### Flow A: Submit / Override Customer Rating (with Idempotency & Striped Concurrency)

```mermaid
sequenceDiagram
    autonumber
    participant Client
    participant Service as InMemoryRatingService
    participant Idem as IdempotencyShard
    participant AgentLock as AgentRatingState (RLock)

    Client->>Service: submit_rating(customer_id, agent_id, rating, request_id)
    Service->>Service: Validate rating in {1..5} & IDs >= 1
    alt Invalid Rating
        Service-->>Client: Raise InvalidRatingError (increment audit alarm metric)
    end
    alt request_id provided
        Service->>Idem: Check existing request_id
        alt Same request_id & same payload
            Idem-->>Client: Return cached RatingReceipt (Idempotent Replay)
        else Same request_id & different payload
            Idem-->>Client: Raise IdempotencyConflictError (409)
        end
    end
    Service->>AgentLock: Acquire per-agent RLock
    alt Agent does not exist (strict mode)
        AgentLock-->>Client: Raise AgentNotFoundError (404)
    end
    alt First rating from customer_id for agent_id
        AgentLock->>AgentLock: rating_sum += rating, rating_count += 1
        AgentLock->>AgentLock: Increment monthly & daily WindowBucket
    else Override existing rating from customer_id
        AgentLock->>AgentLock: delta = rating - prev_rating; rating_sum += delta
        AgentLock->>AgentLock: Move/adjust previous & current WindowBucket
    end
    AgentLock-->>Service: Release RLock, return updated (avg, count)
    Service-->>Client: RatingReceipt(status="CREATED"|"UPDATED", avg_rating, count)
```

### Flow B: Top-K Leaderboard Query (`O(N log K)` Heap Selection)

```mermaid
flowchart LR
    A["get_top_k(k, order)"] --> B["Snapshot (rating_sum, rating_count, agent_id) per rated agent"]
    B --> C{"K < N / 4 ?"}
    C -- "Yes" --> D["heapq.nsmallest(offset + k, key=comparator)"]
    C -- "No" --> E["Timsort full list key=comparator"]
    D --> F["Slice [offset : offset + k]"]
    E --> F
    F --> G["Return list[AgentLeaderboardEntry]"]
```

---

## 10. API Specifications

### A. In-Memory Python SDK (`in_memory_rating`)
```python
service = InMemoryRatingService(require_registered_agent=True)
service.create_agent(agent_id=101, name="Alice")
receipt = service.submit_rating(customer_id=5001, agent_id=101, rating=5, request_id="...")
top_agents = service.get_top_k(k=10, order=RatingOrder.HIGHEST)
monthly = service.get_ratings_in_window(window="2026-12", k=10, order=RatingOrder.HIGHEST)
```

### B. Distributed Production REST API (`services/rating-api`)
| Method | Path | Purpose | Status Codes |
|--------|------|---------|--------------|
| `POST` | `/api/v1/ratings` | Validate & commit rating transactionally with UUID idempotency | `201`, `200`, `409`, `422`, `503` |
| `GET` | `/api/v1/ratings/{request_id}` | Fetch committed rating event by `request_id` | `200`, `404` |
| `GET` | `/api/v1/agents/{agent_id}/ratings/summary` | Get agent average rating, total ratings, min/max, last timestamp | `200` |
| `GET` | `/api/v1/leaderboard?limit=20&offset=0&order=highest&window=` | Query Top-K / paginated sorted agents (global or time-windowed) | `200`, `422` |
| `GET` | `/health/live` & `/health/ready` | Container liveness & PostgreSQL connection pool readiness probes | `200`, `503` |
| `GET` | `/metrics` | Multi-worker aggregated latency histograms, RPS, pool & loop lag | `200` |

---

## 11. Architecture Components

```mermaid
flowchart TD
    Clients["Customers / Open-Loop Load Generator"] --> LB["HAProxy HTTP Load Balancer (Round-Robin + Health Checks)"]
    LB --> API1["FastAPI Rating Replica 1 (0.5 vCPU, 256 MiB, asyncpg pool)"]
    LB --> API2["FastAPI Rating Replica 2..N (Dynamic Scale-Out)"]
    API1 --> PG[("PostgreSQL Primary (ACID WAL, Unique Constraint, Agent Index)")]
    API2 --> PG
    CP["Control Plane & Telemetry Collector"] -. "1s Metrics & Runtime Socket" .-> LB
    CP -. "1s /metrics & Lifecycle" .-> API1
    CP -. "1s Catalog Stats" .-> PG
    CP <--> IM["Isolated Infrastructure Manager (Docker Engine API Allowlist)"]
    UI["React Operations Console (SSE 1Hz)"] <--> CP
```

---

## 12. Engineering Trade-Offs

| Design Dimension | Option A | Option B | Chosen Approach & Trade-Off Analysis |
|------------------|----------|----------|--------------------------------------|
| **Leaderboard Maintenance (90% Writes, 10% Reads)** | **Eager Sorted Tree (`SortedList` / Balanced BST) updated on every write** | **O(1) Per-Agent Hash Map writes + `O(N log K)` Heap / Cached Snapshot on read** | **Option B for 9:1 Write-Heavy Traffic.** With `9,000 writes/sec`, mutating a global sorted tree on every write creates a single global lock bottleneck across all 100k agents! Updating only the target agent's state under a per-agent lock is `O(1)` and contention-free across distinct agents, while Top-K over 100k floats in memory takes `< 15 ms` (and in production can be cached for `100–500 ms` to serve `1,000 reads/sec` effortlessly). |
| **Concurrency Control** | **Single Global Mutex / RWLock** | **Striped / Per-Agent Lock (`RLock`)** | **Per-Agent Lock.** Two customers rating different agents never block each other. Only concurrent updates to the *exact same* hot agent serialize for `< 2 µs`. |
| **Multiple Ratings by Same Customer** | **Latest Override (`dict[customer_id, rating]`)** | **Immutable Append Log (`INSERT` per interaction)** | **Both demonstrated:** LLD engine uses Latest-Override (`O(1)` delta adjustment) to prevent score manipulation; Distributed Lab uses immutable `request_id` ACID inserts in PostgreSQL to demonstrate real write I/O, index growth, and transaction bottlenecks before introducing CQRS/materialized rollups. |
| **Time-Windowed Aggregations** | **Store all raw timestamps & filter on read** | **Pre-aggregated Time Buckets (`YYYY-MM`, `YYYY-MM-DD`)** | **Time Buckets in RAM / Indexed `created_at` in SQL.** Scanning 100M raw records for a monthly leaderboard violates the `200 ms` SLA; `YYYY-MM` buckets bound memory to `~77 MB/year` and compute monthly/yearly Top-K in `< 20 ms`. |
| **Durability vs. Write Latency** | **Async Write-Behind Queue (Kafka / Redis)** | **Synchronous PostgreSQL Transaction Commit before `HTTP 201`** | **Synchronous ACID Commit (Initial Baseline).** Guarantees zero acknowledged data loss on crash, at the cost of tying application concurrency directly to PostgreSQL pool size and `fsync` latency — which is the exact bottleneck our System Design Lab lets you measure empirically! |
