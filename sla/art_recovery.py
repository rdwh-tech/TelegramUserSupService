from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection


async def restore_response_waits(
    connection: AsyncConnection, *, company_id: UUID, ticket_id: UUID, through: datetime,
) -> int:
    """Recover ART waits for the current cycle using only message metadata."""
    raise NotImplementedError
