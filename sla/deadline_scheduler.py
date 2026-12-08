from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from working_hours import WorkingSchedule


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
    raise NotImplementedError
