"""Comprehensive unit & concurrency tests for the Atlassian LLD In-Memory Rating Engine."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from in_memory_rating import (
    AgentNotFoundError,
    DuplicateAgentError,
    IdempotencyConflictError,
    InMemoryRatingService,
    InvalidRatingError,
    RatingOrder,
)


def test_create_agents_and_submit_ratings_sorted_with_tie_breakers() -> None:
    svc = InMemoryRatingService(require_registered_agent=True)
    svc.create_agent(10, "Agent Ten")
    svc.create_agent(20, "Agent Twenty")
    svc.create_agent(30, "Agent Thirty")
    svc.create_agent(40, "Unrated Agent")

    # Agent 20: avg 4.5 across 2 ratings
    svc.submit_rating(customer_id=1, agent_id=20, rating=5)
    svc.submit_rating(customer_id=2, agent_id=20, rating=4)

    # Agent 10: avg 4.5 across 4 ratings -> must rank ABOVE Agent 20 on count tie-breaker!
    for cid, score in [(1, 5), (2, 4), (3, 5), (4, 4)]:
        svc.submit_rating(customer_id=cid, agent_id=10, rating=score)

    # Agent 30: avg 4.5 across 2 ratings -> same avg and count as Agent 20, higher agent_id -> ranks after Agent 20
    svc.submit_rating(customer_id=1, agent_id=30, rating=5)
    svc.submit_rating(customer_id=2, agent_id=30, rating=4)

    board = svc.get_all_ratings(order=RatingOrder.HIGHEST)
    assert [e.agent_id for e in board] == [10, 20, 30]
    assert all(e.average_rating == 4.5 for e in board)

    # Unrated agent excluded by default, included at bottom when requested
    with_unrated = svc.get_all_ratings(order=RatingOrder.HIGHEST, include_unrated=True)
    assert [e.agent_id for e in with_unrated] == [10, 20, 30, 40]
    assert with_unrated[-1].rating_count == 0


def test_customer_override_and_delete_rating_prevent_duplicates() -> None:
    svc = InMemoryRatingService(require_registered_agent=True)
    svc.create_agent(7, "Bond")

    r1 = svc.submit_rating(customer_id=100, agent_id=7, rating=2)
    assert r1.status == "CREATED"
    assert r1.agent_rating_count == 1
    assert r1.agent_average_rating == 2.0

    # Same customer updates rating from 2 -> 5
    r2 = svc.submit_rating(customer_id=100, agent_id=7, rating=5)
    assert r2.status == "UPDATED"
    assert r2.previous_rating == 2
    assert r2.agent_rating_count == 1
    assert r2.agent_average_rating == 5.0

    svc.submit_rating(customer_id=101, agent_id=7, rating=3)
    summary = svc.get_agent_summary(7)
    assert summary.rating_count == 2
    assert summary.average_rating == 4.0

    assert svc.delete_rating(customer_id=100, agent_id=7) is True
    assert svc.delete_rating(customer_id=100, agent_id=7) is False
    summary_after = svc.get_agent_summary(7)
    assert summary_after.rating_count == 1
    assert summary_after.average_rating == 3.0


def test_validation_and_audit_counter() -> None:
    svc = InMemoryRatingService(require_registered_agent=True)
    svc.create_agent(1, "Alpha")

    with pytest.raises(DuplicateAgentError):
        svc.create_agent(1, "Alpha Duplicate")

    with pytest.raises(AgentNotFoundError):
        svc.submit_rating(customer_id=1, agent_id=999, rating=5)

    for bad_score in [0, 6, -3, True, 4.5]:  # type: ignore[list-item]
        with pytest.raises(InvalidRatingError):
            svc.submit_rating(customer_id=1, agent_id=1, rating=bad_score)  # type: ignore[arg-type]

    assert svc.invalid_rating_attempts == 5


def test_top_k_lowest_and_pagination() -> None:
    svc = InMemoryRatingService(require_registered_agent=False)
    # Create 40 agents so heap path (target < N // 4) is exercised for k=5
    for aid in range(1, 41):
        score = (aid % 5) + 1
        svc.submit_rating(customer_id=1, agent_id=aid, rating=score)

    top3 = svc.get_top_k(3, order=RatingOrder.HIGHEST)
    assert len(top3) == 3
    assert all(e.average_rating == 5.0 for e in top3)
    assert [e.agent_id for e in top3] == [4, 9, 14]

    page2 = svc.get_top_k(3, order=RatingOrder.HIGHEST, offset=3)
    assert [e.agent_id for e in page2] == [19, 24, 29]

    lowest2 = svc.get_top_k(2, order=RatingOrder.LOWEST)
    assert all(e.average_rating == 1.0 for e in lowest2)
    assert [e.agent_id for e in lowest2] == [5, 10]


def test_time_windowed_ratings_monthly_yearly_and_range() -> None:
    svc = InMemoryRatingService(require_registered_agent=True)
    svc.create_agents_bulk([(1, "A1"), (2, "A2")])

    nov = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
    dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    svc.submit_rating(1, 1, 2, timestamp=nov)
    svc.submit_rating(2, 1, 5, timestamp=dec)
    svc.submit_rating(1, 2, 4, timestamp=dec)

    nov_board = svc.get_ratings_in_window("2026-11")
    assert len(nov_board) == 1
    assert nov_board[0].agent_id == 1 and nov_board[0].average_rating == 2.0

    dec_board = svc.get_ratings_in_window("2026-12")
    assert [e.agent_id for e in dec_board] == [1, 2]
    assert dec_board[0].average_rating == 5.0

    year_board = svc.get_ratings_in_window("2026")
    assert [e.agent_id for e in year_board] == [2, 1]  # A2=4.0 vs A1=3.5

    range_board = svc.get_ratings_in_window((date(2026, 12, 1), date(2026, 12, 31)))
    assert [e.agent_id for e in range_board] == [1, 2]


def test_idempotency_replay_and_conflict() -> None:
    svc = InMemoryRatingService(require_registered_agent=False)
    r1 = svc.submit_rating(10, 50, 5, request_id="req-abc-1")
    assert r1.status == "CREATED"

    r2 = svc.submit_rating(10, 50, 5, request_id="req-abc-1")
    assert r2.status == "EXISTING"
    assert svc.get_agent_summary(50).rating_count == 1

    with pytest.raises(IdempotencyConflictError):
        svc.submit_rating(10, 50, 1, request_id="req-abc-1")


def test_high_concurrency_updates_to_hot_agent() -> None:
    svc = InMemoryRatingService(require_registered_agent=True)
    svc.create_agent(99, "Hot Agent")

    num_customers = 400

    def rate(cid: int) -> None:
        score = (cid % 5) + 1
        svc.submit_rating(customer_id=cid, agent_id=99, rating=score)
        # Second override to fixed 4
        svc.submit_rating(customer_id=cid, agent_id=99, rating=4)

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(rate, range(1, num_customers + 1)))

    summary = svc.get_agent_summary(99)
    assert summary.rating_count == num_customers
    assert summary.average_rating == 4.0
