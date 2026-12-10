from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


from database import company_transaction


@dataclass(frozen=True)
class ReconciliationCandidate:
    ticket_id: UUID
    updated_at: datetime


async def find_tickets_to_reconcile(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    watermark: datetime | None,
    through: datetime,
    limit: int,
    after: ReconciliationCandidate | None = None,
) -> list[ReconciliationCandidate]:
    """Read one bounded page of missing tickets or tickets with recent changes or messages."""
    if limit <= 0:
        raise ValueError("limit must be positive")

    rows = await connection.execute(text("""
        SELECT ticket.id, ticket.updated_at
        FROM public.tickets AS ticket
        WHERE ticket.company_id = :company_id
          AND ticket.updated_at <= :through
          AND (
              COALESCE(ticket.updated_at > CAST(:watermark AS timestamptz), TRUE)
              OR NOT EXISTS (
                  SELECT 1
                  FROM analytics.ticket_state AS state
                  WHERE state.ticket_id = ticket.id AND state.company_id = ticket.company_id
              )
              OR EXISTS (
                  SELECT 1 FROM public.ticket_messages AS message
                  WHERE message.ticket_id = ticket.id
                    AND message.created_at > CAST(:watermark AS timestamptz)
                    AND message.created_at <= :through
                    AND message.sender_type IN ('client', 'operator')
              )
          )
          AND (
              CAST(:after_updated_at AS timestamptz) IS NULL
              OR (ticket.updated_at, ticket.id) > (:after_updated_at, :after_ticket_id)
          )
        ORDER BY ticket.updated_at, ticket.id
        LIMIT :limit
    """), {
        "company_id": company_id,
        "watermark": watermark,
        "through": through,
        "after_updated_at": after.updated_at if after is not None else None,
        "after_ticket_id": after.ticket_id if after is not None else None,
        "limit": limit,
    })
    return [ReconciliationCandidate(ticket_id, updated_at) for ticket_id, updated_at in rows]


async def reconcile_company(
    engine: AsyncEngine,
    *,
    company_id: UUID,
    through: datetime,
    page_size: int,
    restore_ticket: Callable[[AsyncConnection, ReconciliationCandidate], Awaitable[None]],
) -> int:
    """Restore one company's candidates and advance its checkpoint atomically."""
    key = f"tickets_watermark:{company_id}"
    processed = 0
    async with company_transaction(engine, company_id) as connection:
        locked = await connection.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key},
        )
        if not locked:
            return 0

        watermark = await connection.scalar(
            text("SELECT value FROM analytics.sync_state WHERE key = :key"), {"key": key},
        )
        if watermark is not None and watermark > through:
            return 0

        after = None
        while True:
            candidates = await find_tickets_to_reconcile(
                connection,
                company_id=company_id, watermark=watermark, through=through,
                limit=page_size, after=after,
            )
            for candidate in candidates:
                await restore_ticket(connection, candidate)
            processed += len(candidates)
            if len(candidates) < page_size:
                break
            after = candidates[-1]

        await connection.execute(text("""
            INSERT INTO analytics.sync_state (key, value) VALUES (:key, :through)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            WHERE sync_state.value < EXCLUDED.value
        """), {"key": key, "through": through})
    return processed
