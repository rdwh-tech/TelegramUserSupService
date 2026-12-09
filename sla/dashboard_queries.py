from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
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
    avg_response_minutes: Decimal | None = None
    sla_violations_count: int | None = None
    sla_compliance_percent: Decimal | None = None


async def read_ticket_overview(
    connection: AsyncConnection, *, company_id: UUID, filters: DashboardFilters,
) -> TicketOverview:
    """Summarize tickets and their recorded metrics for the selected cohort."""
    result = await connection.execute(text("""
        SELECT
            NULLIF(count(*), 0) AS total_tickets,
            CASE WHEN count(*) > 0
                THEN count(*) FILTER (WHERE ticket.status IN ('new', 'in_progress', 'waiting_client'))
            END AS active_tickets,
            CASE WHEN count(*) > 0
                THEN count(*) FILTER (WHERE ticket.status = 'closed')
            END AS closed_tickets,
            avg(metrics.actual_frt_minutes) AS avg_first_response_minutes,
            avg(metrics.actual_ttr_minutes) AS avg_resolution_minutes
        FROM public.tickets AS ticket
        LEFT JOIN public.ticket_sla_metrics AS metrics ON metrics.ticket_id = ticket.id
        WHERE ticket.company_id = :company_id
          AND ticket.created_at BETWEEN :from_at AND :to_at
          AND (CAST(:status AS public.ticket_status) IS NULL OR ticket.status = CAST(:status AS public.ticket_status))
          AND (
              CAST(:operator_id AS uuid) IS NULL
              OR CASE WHEN ticket.status = 'closed'
                      THEN ticket.last_operator_id ELSE ticket.assigned_operator_id END = :operator_id
          )
    """), {
        "company_id": company_id,
        "from_at": filters.from_at,
        "to_at": filters.to_at,
        "status": filters.status.value if filters.status is not None else None,
        "operator_id": filters.operator_id,
    })
    return TicketOverview(**result.mappings().one())
