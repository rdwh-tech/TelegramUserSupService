from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from sla_math import SLAResult


async def store_ticket_metrics(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_id: UUID,
    result: SLAResult,
    calculated_at: datetime,
) -> bool:
    raise NotImplementedError
