from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection


async def process_ticket_deadline(
    connection: AsyncConnection, ticket_id: UUID, now: datetime, *, company_id: UUID,
) -> datetime | None:
    """Persist metrics and any newly detected deadline breaches for a locked ticket."""
    raise NotImplementedError
