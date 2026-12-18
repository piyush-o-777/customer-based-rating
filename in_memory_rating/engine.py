"""Thread-safe In-Memory Customer Support Agent Rating System.

Covers all Atlassian LLD / HLD functional and non-functional requirements:
- Pre-registered or auto-registered support agents
- Accept & update (override with latest) customer ratings (1..5 integer validation)
- Prevent duplicate counting per (customer_id, agent_id)
- Request-level idempotency via request_id (replay vs 409 conflict detection)
- Deterministic tie-breaking: average_rating -> rating_count (DESC) -> agent_id (ASC)
- Highest & Lowest Top-K leaderboards with pagination (O(N log K) heap selection)
- Time-windowed average ratings (YYYY-MM monthly, YYYY yearly, YYYY-MM-DD daily, or date range)
- Per-agent fine-grained locking for high-concurrency updates without global write contention
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
import heapq
import logging
import threading
from typing import Iterable

logger = logging.getLogger("in_memory_rating")


class RatingError(Exception):
    """Base exception for domain errors in the rating engine."""


class InvalidRatingError(RatingError):
    """Raised when a rating or identifier fails domain validation."""


class AgentNotFoundError(RatingError):
    """Raised when an operation references an unregistered support agent."""


class DuplicateAgentError(RatingError):
    """Raised when attempting to register an agent_id that already exists."""


class IdempotencyConflictError(RatingError):
    """Raised when a request_id is reused with a different rating payload."""


class RatingOrder(str, Enum):
    HIGHEST = "highest"
    LOWEST = "lowest"


@dataclass(frozen=True, slots=True)
class Agent:
    agent_id: int
    name: str
    created_at: datetime


@dataclass(slots=True)
class WindowBucket:
    rating_sum: int = 0
    rating_count: int = 0

    def add(self, score: int) -> None:
        self.rating_sum += score
        self.rating_count += 1

    def remove(self, score: int) -> None:
        self.rating_sum -= score
        self.rating_count -= 1


@dataclass(frozen=True, slots=True)
class CustomerRatingEntry:
    rating: int
    month_key: str
    day_key: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AgentLeaderboardEntry:
    agent_id: int
    agent_name: str
    average_rating: float
    rating_count: int


@dataclass(frozen=True, slots=True)
class RatingReceipt:
    status: str  # "CREATED", "UPDATED", or "EXISTING"
    customer_id: int
    agent_id: int
    rating: int
    previous_rating: int | None
    agent_average_rating: float
    agent_rating_count: int
    request_id: str | None
    updated_at: datetime


@dataclass(slots=True)
class _AgentState:
    agent: Agent
    lock: threading.RLock = field(default_factory=threading.RLock)
    rating_sum: int = 0
    rating_count: int = 0
    customer_ratings: dict[int, CustomerRatingEntry] = field(default_factory=dict)
    monthly_buckets: dict[str, WindowBucket] = field(default_factory=dict)
    daily_buckets: dict[str, WindowBucket] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _IdempotencyRecord:
    fingerprint: tuple[int, int, int]
    receipt: RatingReceipt


def _validate_positive_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidRatingError(f"{field_name} must be a positive integer >= 1, got {value!r}")


def _validate_rating_score(rating: int) -> None:
    if isinstance(rating, bool) or not isinstance(rating, int) or not (1 <= rating <= 5):
        raise InvalidRatingError(
            f"rating must be a whole integer between 1 and 5 inclusive, got {rating!r}"
        )


def _sort_key_highest(entry: AgentLeaderboardEntry) -> tuple[float, int, int]:
    # Negate average_rating and rating_count so standard ascending sort/nsmallest ranks:
    # 1) higher average_rating first, 2) higher rating_count first, 3) smaller agent_id first.
    return (-entry.average_rating, -entry.rating_count, entry.agent_id)


def _sort_key_lowest(entry: AgentLeaderboardEntry) -> tuple[float, int, int]:
    # For lowest ratings:
    # 1) lower average_rating first (with unrated placed last when included),
    # 2) higher rating_count first (more statistically confident low rating),
    # 3) smaller agent_id first.
    unrated_flag = 1 if entry.rating_count == 0 else 0
    return (
        float("inf") if unrated_flag else entry.average_rating,
        -entry.rating_count,
        entry.agent_id,
    )


class InMemoryRatingService:
    """High-concurrency in-memory rating service with O(1) writes and O(N log K) Top-K queries."""

    def __init__(
        self,
        require_registered_agent: bool = True,
        idempotency_shards: int = 64,
    ) -> None:
        self._require_registered_agent = require_registered_agent
        self._registry_lock = threading.RLock()
        self._agents: dict[int, _AgentState] = {}

        self._idem_shard_count = max(1, idempotency_shards)
        self._idem_locks = [threading.Lock() for _ in range(self._idem_shard_count)]
        self._idem_shards: list[dict[str, _IdempotencyRecord]] = [
            {} for _ in range(self._idem_shard_count)
        ]

        self._audit_lock = threading.Lock()
        self._invalid_rating_attempts = 0

    @property
    def invalid_rating_attempts(self) -> int:
        with self._audit_lock:
            return self._invalid_rating_attempts

    @property
    def agent_count(self) -> int:
        with self._registry_lock:
            return len(self._agents)

    def _record_invalid_attempt(self, reason: str, **context: object) -> None:
        with self._audit_lock:
            self._invalid_rating_attempts += 1
        logger.warning("invalid_rating_rejected: %s | context=%s", reason, context)

    def create_agent(self, agent_id: int, name: str | None = None) -> Agent:
        _validate_positive_int(agent_id, "agent_id")
        clean_name = (name or f"Agent-{agent_id}").strip()
        if not clean_name:
            raise InvalidRatingError("agent name cannot be empty")

        now = datetime.now(timezone.utc)
        with self._registry_lock:
            if agent_id in self._agents:
                raise DuplicateAgentError(f"Agent {agent_id} already exists")
            agent = Agent(agent_id=agent_id, name=clean_name, created_at=now)
            self._agents[agent_id] = _AgentState(agent=agent)
            return agent

    def create_agents_bulk(self, agents: Iterable[tuple[int, str | None] | int]) -> int:
        """Bulk-create agents atomically under the registry lock. Returns number of newly created agents."""
        now = datetime.now(timezone.utc)
        prepared: list[tuple[int, str]] = []
        for item in agents:
            if isinstance(item, tuple):
                aid, raw_name = item
            else:
                aid, raw_name = item, None
            _validate_positive_int(aid, "agent_id")
            prepared.append((aid, (raw_name or f"Agent-{aid}").strip()))

        created = 0
        with self._registry_lock:
            for aid, clean_name in prepared:
                if aid not in self._agents:
                    self._agents[aid] = _AgentState(
                        agent=Agent(agent_id=aid, name=clean_name, created_at=now)
                    )
                    created += 1
        return created

    def _resolve_agent_state(self, agent_id: int) -> _AgentState:
        state = self._agents.get(agent_id)
        if state is not None:
            return state
        with self._registry_lock:
            state = self._agents.get(agent_id)
            if state is not None:
                return state
            if self._require_registered_agent:
                raise AgentNotFoundError(f"Support agent {agent_id} is not registered")
            agent = Agent(
                agent_id=agent_id,
                name=f"Agent-{agent_id}",
                created_at=datetime.now(timezone.utc),
            )
            state = _AgentState(agent=agent)
            self._agents[agent_id] = state
            return state

    def submit_rating(
        self,
        customer_id: int,
        agent_id: int,
        rating: int,
        *,
        request_id: str | None = None,
        timestamp: datetime | None = None,
    ) -> RatingReceipt:
        """Add or update (override with latest) a customer's rating for an agent."""
        try:
            _validate_positive_int(customer_id, "customer_id")
            _validate_positive_int(agent_id, "agent_id")
            _validate_rating_score(rating)
        except InvalidRatingError as exc:
            self._record_invalid_attempt(
                str(exc), customer_id=customer_id, agent_id=agent_id, rating=rating
            )
            raise

        ts = timestamp.astimezone(timezone.utc) if timestamp else datetime.now(timezone.utc)
        month_key = ts.strftime("%Y-%m")
        day_key = ts.strftime("%Y-%m-%d")
        fingerprint = (customer_id, agent_id, rating)

        if request_id is not None:
            clean_req_id = request_id.strip()
            if not clean_req_id:
                raise InvalidRatingError("request_id cannot be blank when provided")
            shard_idx = hash(clean_req_id) % self._idem_shard_count
            idem_lock = self._idem_locks[shard_idx]
            idem_map = self._idem_shards[shard_idx]
            with idem_lock:
                existing = idem_map.get(clean_req_id)
                if existing is not None:
                    if existing.fingerprint != fingerprint:
                        raise IdempotencyConflictError(
                            f"request_id {clean_req_id!r} was already used with a different payload"
                        )
                    return RatingReceipt(
                        status="EXISTING",
                        customer_id=existing.receipt.customer_id,
                        agent_id=existing.receipt.agent_id,
                        rating=existing.receipt.rating,
                        previous_rating=existing.receipt.previous_rating,
                        agent_average_rating=existing.receipt.agent_average_rating,
                        agent_rating_count=existing.receipt.agent_rating_count,
                        request_id=clean_req_id,
                        updated_at=existing.receipt.updated_at,
                    )
                receipt = self._apply_rating_mutation(
                    customer_id=customer_id,
                    agent_id=agent_id,
                    rating=rating,
                    month_key=month_key,
                    day_key=day_key,
                    ts=ts,
                    request_id=clean_req_id,
                )
                idem_map[clean_req_id] = _IdempotencyRecord(
                    fingerprint=fingerprint, receipt=receipt
                )
                return receipt

        return self._apply_rating_mutation(
            customer_id=customer_id,
            agent_id=agent_id,
            rating=rating,
            month_key=month_key,
            day_key=day_key,
            ts=ts,
            request_id=None,
        )

    def _apply_rating_mutation(
        self,
        *,
        customer_id: int,
        agent_id: int,
        rating: int,
        month_key: str,
        day_key: str,
        ts: datetime,
        request_id: str | None,
    ) -> RatingReceipt:
        state = self._resolve_agent_state(agent_id)
        with state.lock:
            prev = state.customer_ratings.get(customer_id)
            if prev is None:
                state.rating_sum += rating
                state.rating_count += 1
                state.monthly_buckets.setdefault(month_key, WindowBucket()).add(rating)
                state.daily_buckets.setdefault(day_key, WindowBucket()).add(rating)
                status = "CREATED"
                prev_score: int | None = None
            else:
                prev_score = prev.rating
                state.rating_sum += rating - prev_score

                old_month_bucket = state.monthly_buckets.get(prev.month_key)
                if old_month_bucket is not None:
                    old_month_bucket.remove(prev_score)
                    if old_month_bucket.rating_count <= 0:
                        state.monthly_buckets.pop(prev.month_key, None)
                state.monthly_buckets.setdefault(month_key, WindowBucket()).add(rating)

                old_day_bucket = state.daily_buckets.get(prev.day_key)
                if old_day_bucket is not None:
                    old_day_bucket.remove(prev_score)
                    if old_day_bucket.rating_count <= 0:
                        state.daily_buckets.pop(prev.day_key, None)
                state.daily_buckets.setdefault(day_key, WindowBucket()).add(rating)
                status = "UPDATED"

            state.customer_ratings[customer_id] = CustomerRatingEntry(
                rating=rating,
                month_key=month_key,
                day_key=day_key,
                updated_at=ts,
            )
            avg = round(state.rating_sum / state.rating_count, 4) if state.rating_count else 0.0
            count = state.rating_count

        return RatingReceipt(
            status=status,
            customer_id=customer_id,
            agent_id=agent_id,
            rating=rating,
            previous_rating=prev_score,
            agent_average_rating=avg,
            agent_rating_count=count,
            request_id=request_id,
            updated_at=ts,
        )

    def delete_rating(self, customer_id: int, agent_id: int) -> bool:
        """Delete a customer's previously submitted rating for an agent. Returns True if deleted."""
        _validate_positive_int(customer_id, "customer_id")
        _validate_positive_int(agent_id, "agent_id")
        state = self._resolve_agent_state(agent_id)
        with state.lock:
            prev = state.customer_ratings.pop(customer_id, None)
            if prev is None:
                return False
            state.rating_sum -= prev.rating
            state.rating_count -= 1
            mb = state.monthly_buckets.get(prev.month_key)
            if mb is not None:
                mb.remove(prev.rating)
                if mb.rating_count <= 0:
                    state.monthly_buckets.pop(prev.month_key, None)
            db = state.daily_buckets.get(prev.day_key)
            if db is not None:
                db.remove(prev.rating)
                if db.rating_count <= 0:
                    state.daily_buckets.pop(prev.day_key, None)
            return True

    def get_agent_summary(self, agent_id: int) -> AgentLeaderboardEntry:
        """Retrieve exact average rating and unique customer rating count for a single agent."""
        _validate_positive_int(agent_id, "agent_id")
        state = self._agents.get(agent_id)
        if state is None:
            raise AgentNotFoundError(f"Support agent {agent_id} is not registered")
        with state.lock:
            avg = round(state.rating_sum / state.rating_count, 4) if state.rating_count else 0.0
            return AgentLeaderboardEntry(
                agent_id=state.agent.agent_id,
                agent_name=state.agent.name,
                average_rating=avg,
                rating_count=state.rating_count,
            )

    def _collect_entries(self, include_unrated: bool) -> list[AgentLeaderboardEntry]:
        with self._registry_lock:
            states = list(self._agents.values())

        entries: list[AgentLeaderboardEntry] = []
        for state in states:
            with state.lock:
                cnt = state.rating_count
                s = state.rating_sum
                agent = state.agent
            if cnt == 0 and not include_unrated:
                continue
            avg = round(s / cnt, 4) if cnt > 0 else 0.0
            entries.append(
                AgentLeaderboardEntry(
                    agent_id=agent.agent_id,
                    agent_name=agent.name,
                    average_rating=avg,
                    rating_count=cnt,
                )
            )
        return entries

    def get_all_ratings(
        self,
        *,
        order: RatingOrder = RatingOrder.HIGHEST,
        include_unrated: bool = False,
    ) -> list[AgentLeaderboardEntry]:
        """Return all rated agents sorted deterministically by (average_rating, rating_count, agent_id)."""
        entries = self._collect_entries(include_unrated=include_unrated)
        key_fn = _sort_key_highest if order == RatingOrder.HIGHEST else _sort_key_lowest
        entries.sort(key=key_fn)
        return entries

    def get_top_k(
        self,
        k: int,
        *,
        order: RatingOrder = RatingOrder.HIGHEST,
        offset: int = 0,
        include_unrated: bool = False,
    ) -> list[AgentLeaderboardEntry]:
        """Return Top-K agents (highest or lowest) with pagination using O(N log(offset+K)) heap selection."""
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise InvalidRatingError(f"k must be an integer >= 1, got {k!r}")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise InvalidRatingError(f"offset must be an integer >= 0, got {offset!r}")

        entries = self._collect_entries(include_unrated=include_unrated)
        target = offset + k
        key_fn = _sort_key_highest if order == RatingOrder.HIGHEST else _sort_key_lowest

        if target < len(entries) // 4:
            top_slice = heapq.nsmallest(target, entries, key=key_fn)
            return top_slice[offset:target]

        entries.sort(key=key_fn)
        return entries[offset:target]

    def get_ratings_in_window(
        self,
        window: str | tuple[date, date],
        *,
        k: int | None = None,
        offset: int = 0,
        order: RatingOrder = RatingOrder.HIGHEST,
    ) -> list[AgentLeaderboardEntry]:
        """Calculate average ratings restricted to a time window.

        Supported window formats:
        - "YYYY-MM": single calendar month (e.g., "2026-12")
        - "YYYY": full calendar year (e.g., "2026")
        - "YYYY-MM-DD": single UTC day (e.g., "2026-12-17")
        - (start_date, end_date): inclusive Python date range over daily buckets
        """
        if offset < 0:
            raise InvalidRatingError("offset must be >= 0")
        if k is not None and k < 1:
            raise InvalidRatingError("k must be >= 1 when specified")

        with self._registry_lock:
            states = list(self._agents.values())

        entries: list[AgentLeaderboardEntry] = []
        if isinstance(window, tuple):
            start_d, end_d = window
            if start_d > end_d:
                raise InvalidRatingError("window start_date cannot be after end_date")
            start_iso = start_d.isoformat()
            end_iso = end_d.isoformat()
            for state in states:
                with state.lock:
                    total_sum = 0
                    total_cnt = 0
                    for day_key, bucket in state.daily_buckets.items():
                        if start_iso <= day_key <= end_iso:
                            total_sum += bucket.rating_sum
                            total_cnt += bucket.rating_count
                    agent = state.agent
                if total_cnt > 0:
                    entries.append(
                        AgentLeaderboardEntry(
                            agent_id=agent.agent_id,
                            agent_name=agent.name,
                            average_rating=round(total_sum / total_cnt, 4),
                            rating_count=total_cnt,
                        )
                    )
        elif isinstance(window, str):
            clean = window.strip()
            if len(clean) == 7 and clean[4] == "-":  # YYYY-MM
                for state in states:
                    with state.lock:
                        b = state.monthly_buckets.get(clean)
                        s = b.rating_sum if b else 0
                        c = b.rating_count if b else 0
                        agent = state.agent
                    if c > 0:
                        entries.append(
                            AgentLeaderboardEntry(
                                agent_id=agent.agent_id,
                                agent_name=agent.name,
                                average_rating=round(s / c, 4),
                                rating_count=c,
                            )
                        )
            elif len(clean) == 4 and clean.isdigit():  # YYYY
                prefix = f"{clean}-"
                for state in states:
                    with state.lock:
                        s = 0
                        c = 0
                        for mk, b in state.monthly_buckets.items():
                            if mk.startswith(prefix):
                                s += b.rating_sum
                                c += b.rating_count
                        agent = state.agent
                    if c > 0:
                        entries.append(
                            AgentLeaderboardEntry(
                                agent_id=agent.agent_id,
                                agent_name=agent.name,
                                average_rating=round(s / c, 4),
                                rating_count=c,
                            )
                        )
            elif len(clean) == 10 and clean[4] == "-" and clean[7] == "-":  # YYYY-MM-DD
                for state in states:
                    with state.lock:
                        b = state.daily_buckets.get(clean)
                        s = b.rating_sum if b else 0
                        c = b.rating_count if b else 0
                        agent = state.agent
                    if c > 0:
                        entries.append(
                            AgentLeaderboardEntry(
                                agent_id=agent.agent_id,
                                agent_name=agent.name,
                                average_rating=round(s / c, 4),
                                rating_count=c,
                            )
                        )
            else:
                raise InvalidRatingError(
                    f"Unsupported window format {window!r}. Expected 'YYYY', 'YYYY-MM', 'YYYY-MM-DD', or (start_date, end_date)."
                )
        else:
            raise InvalidRatingError(f"Unsupported window type: {type(window).__name__}")

        key_fn = _sort_key_highest if order == RatingOrder.HIGHEST else _sort_key_lowest
        if k is not None and (offset + k) < len(entries) // 4:
            return heapq.nsmallest(offset + k, entries, key=key_fn)[offset : offset + k]

        entries.sort(key=key_fn)
        if k is None:
            return entries[offset:]
        return entries[offset : offset + k]
