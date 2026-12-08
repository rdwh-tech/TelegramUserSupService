from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection


async def claim_due_tickets(
    connection: AsyncConnection, *, company_id: UUID, now: datetime, limit: int,
) -> list[UUID]:
    """Lock a batch of due tickets until the caller's company transaction ends."""
    raise NotImplementedError
