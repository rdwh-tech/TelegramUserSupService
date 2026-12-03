from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from database import company_transaction


async def process_event_once(
    engine: AsyncEngine,
    event_id: UUID,
    company_id: UUID,
    apply_event: Callable[[AsyncConnection], Awaitable[None]],
) -> bool:
    """Run the handler in the company's transaction and return whether the event was new."""
    async with company_transaction(engine, company_id) as connection:
        claimed_event_id = await connection.scalar(
            text("""
                INSERT INTO analytics.processed_events (event_id)
                VALUES (:event_id)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING event_id
            """),
            {"event_id": event_id},
        )
        if claimed_event_id is None:
            return False

        await apply_event(connection)
    return True


async def process_delivery(
    engine: AsyncEngine,
    event_id: UUID,
    company_id: UUID,
    apply_event: Callable[[AsyncConnection], Awaitable[None]],
    *,
    acknowledge: Callable[[], Awaitable[None]],
) -> bool:
    raise NotImplementedError
