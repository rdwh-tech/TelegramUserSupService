from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection


class TicketStatus(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    WAITING_CLIENT = "waiting_client"
    CLOSED = "closed"


class StatusChangeResult(StrEnum):
    APPLIED = "applied"
    STALE = "stale"
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class TicketStatusChange:
    company_id: UUID
    ticket_id: UUID
    new_status: TicketStatus
    changed_at: datetime
    occurred_at: datetime


async def apply_status_change(
    connection: AsyncConnection, change: TicketStatusChange
) -> StatusChangeResult:
    raise NotImplementedError
