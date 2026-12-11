from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from metrics_persistence import read_ticket_timers
from ticket_sla_status import TicketSLAStatus, build_ticket_sla_status


async def read_saved_ticket_statuses(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_ids: Sequence[UUID],
    now: datetime,
) -> dict[UUID, TicketSLAStatus]:
    """Read current SLA values for requested tickets with a saved analytics state."""
    if not ticket_ids:
        return {}

    rows = await connection.execute(text("""
        SELECT state.ticket_id, state.escalation_level, state.cycle_started_at, state.escalated_at,
               state.first_response_at, state.closed_at, state.policy, state.schedule
        FROM analytics.ticket_state AS state
        JOIN public.tickets AS ticket
          ON ticket.id = state.ticket_id AND ticket.company_id = state.company_id
        WHERE state.company_id = :company_id AND state.ticket_id = ANY(CAST(:ticket_ids AS uuid[]))
    """), {"company_id": company_id, "ticket_ids": list(ticket_ids)})

    return {
        row["ticket_id"]: build_ticket_sla_status(
            row["ticket_id"], row["escalation_level"], read_ticket_timers(row), now=now,
        )
        for row in rows.mappings()
    }


async def read_ticket_statuses(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_ids: Sequence[UUID],
    now: datetime,
) -> dict[UUID, TicketSLAStatus]:
    """Read saved statuses and calculate any missing statuses from the source database."""
    raise NotImplementedError
