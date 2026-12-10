from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from ticket_sla_status import TicketSLAStatus


async def read_saved_ticket_statuses(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_ids: Sequence[UUID],
    now: datetime,
) -> dict[UUID, TicketSLAStatus]:
    """Read current SLA values for requested tickets with a saved analytics state."""
    raise NotImplementedError
