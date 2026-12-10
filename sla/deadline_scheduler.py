import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from math import isfinite
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from database import company_transaction
from sla_math import warning_minutes
from working_hours import WorkingSchedule, add_working_minutes


logger = logging.getLogger(__name__)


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
    """Process due tickets and update their schedule within one company transaction.

    The handler uses this connection for its database writes and returns the
    next future check, or None when the ticket no longer needs a scheduled check.
    """
    update_schedule = text("""
        UPDATE analytics.ticket_state
        SET next_check_at = :next_check_at
        WHERE company_id = :company_id AND ticket_id = :ticket_id
    """)
    async with company_transaction(engine, company_id) as connection:
        ticket_ids = await claim_due_tickets(
            connection, company_id=company_id, now=now, limit=limit,
        )
        for ticket_id in ticket_ids:
            next_check_at = await process_ticket(connection, ticket_id, now)
            if next_check_at is not None and next_check_at <= now:
                raise ValueError("next check must be after now")
            await connection.execute(
                update_schedule,
                {"company_id": company_id, "ticket_id": ticket_id, "next_check_at": next_check_at},
            )
    return len(ticket_ids)


async def run_deadline_scheduler(
    run_sweep: Callable[[datetime], Awaitable[None]],
    stop: asyncio.Event,
    *,
    interval_seconds: float = 15,
) -> None:
    """Run deadline checks until the application stops the worker."""
    await run_periodic_sweep(run_sweep, stop, interval_seconds=interval_seconds)


async def run_periodic_sweep(
    run_sweep: Callable[[datetime], Awaitable[None]],
    stop: asyncio.Event,
    *,
    interval_seconds: float,
) -> None:
    """Run sweeps without overlap and finish the active sweep on shutdown."""
    if not isfinite(interval_seconds) or interval_seconds <= 0:
        raise ValueError("interval_seconds must be finite and positive")

    loop = asyncio.get_running_loop()
    while not stop.is_set():
        next_start = loop.time() + interval_seconds
        try:
            await run_sweep(datetime.now(UTC))
        except Exception:
            logger.exception("SLA periodic sweep failed")

        try:
            await asyncio.wait_for(stop.wait(), timeout=max(0.0, next_start - loop.time()))
        except TimeoutError:
            continue
