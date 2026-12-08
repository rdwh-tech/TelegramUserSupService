from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection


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
    """Read one bounded page of changed tickets and tickets missing from SLA state."""
    raise NotImplementedError
