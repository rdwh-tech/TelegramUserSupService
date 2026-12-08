from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from sla_math import warning_minutes
from working_hours import WorkingSchedule, add_working_minutes


async def claim_due_tickets(
    connection: AsyncConnection, *, company_id: UUID, now: datetime, limit: int,
) -> list[UUID]:
    """Lock a batch of due tickets until the caller's company transaction ends."""
    if limit <= 0:
        raise ValueError("limit must be positive")

    ticket_ids = await connection.scalars(
        text("""
            SELECT ticket_id
            FROM analytics.ticket_state
            WHERE company_id = :company_id AND next_check_at <= :now
            ORDER BY next_check_at, ticket_id
            LIMIT :limit
            FOR UPDATE SKIP LOCKED
        """),
        {"company_id": company_id, "now": now, "limit": limit},
    )
    return list(ticket_ids)


def next_timer_check(
    schedule: WorkingSchedule, *, started_at: datetime, limit_minutes: int, now: datetime,
) -> datetime | None:
    """Return the next future threshold for an active SLA timer."""
    if limit_minutes <= 0:
        raise ValueError("SLA limit must be positive")

    warning_at = add_working_minutes(schedule, started_at, warning_minutes(limit_minutes))
    if warning_at is None or warning_at > now:
        return warning_at

    # A breach requires positive working time beyond the exact deadline.
    working_tick = datetime.resolution / timedelta(minutes=1)
    breach_at = add_working_minutes(schedule, started_at, limit_minutes + working_tick)
    if breach_at is not None and breach_at > now:
        return breach_at
    return None


async def process_due_batch(
    engine: AsyncEngine,
    *,
    company_id: UUID,
    now: datetime,
    limit: int,
    process_ticket: Callable[[AsyncConnection, UUID, datetime], Awaitable[datetime | None]],
) -> int:
    """Process due tickets and update their schedule within one company transaction."""
    raise NotImplementedError
