from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from ticket_state import TicketAssignment, TicketCreation, TicketEscalation, TicketStatusChange


type TicketOperation = TicketCreation | TicketStatusChange | TicketAssignment | TicketEscalation


class TicketStateNotReady(LookupError):
    """The transition arrived before this company has a state row for the ticket."""


def decode_ticket_event(
    event_type: str,
    *,
    company_id: UUID,
    occurred_at: datetime,
    payload: dict[str, object],
) -> TicketOperation | None:
    raise NotImplementedError


async def apply_ticket_event(connection: AsyncConnection, operation: TicketOperation) -> bool:
    raise NotImplementedError
