from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class OperatorClosedTickets:
    operator_id: UUID
    closed_tickets: int


async def read_operator_closed_tickets(
    connection: AsyncConnection, *, company_id: UUID, from_at: datetime, to_at: datetime,
    operator_id: UUID | None = None,
) -> list[OperatorClosedTickets]:
    """Count closed tickets for one or all operators in the selected company."""
    raise NotImplementedError
