from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from ticket_state import TicketStatus


@dataclass(frozen=True)
class DashboardFilters:
    from_at: datetime
    to_at: datetime
    status: TicketStatus | None = None
    operator_id: UUID | None = None


@dataclass(frozen=True)
class TicketOverview:
    total_tickets: int | None
    active_tickets: int | None
    closed_tickets: int | None
    avg_first_response_minutes: Decimal | None
    avg_resolution_minutes: Decimal | None


async def read_ticket_overview(
    connection: AsyncConnection, *, company_id: UUID, filters: DashboardFilters,
) -> TicketOverview:
    """Summarize tickets and their recorded metrics for the selected cohort."""
    raise NotImplementedError
