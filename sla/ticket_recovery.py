from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from reconciliation import ReconciliationCandidate


async def restore_missing_ticket_state(
    connection: AsyncConnection,
    candidate: ReconciliationCandidate,
    *,
    company_id: UUID,
    calculated_at: datetime,
) -> None:
    """Restore a missing SLA state from the authoritative current cycle."""
    raise NotImplementedError
