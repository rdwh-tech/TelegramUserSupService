from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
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
    rows = await connection.execute(text("""
        SELECT operator.id, count(ticket.id)
        FROM public.users AS operator
        LEFT JOIN public.tickets AS ticket
          ON ticket.company_id = operator.company_id
         AND ticket.last_operator_id = operator.id
         AND ticket.status = 'closed'
         AND ticket.created_at BETWEEN :from_at AND :to_at
        WHERE operator.company_id = :company_id
          AND operator.role IN ('operator_l1', 'operator_l2')
          AND (CAST(:operator_id AS uuid) IS NULL OR operator.id = :operator_id)
        GROUP BY operator.id
        ORDER BY operator.id
    """), {
        "company_id": company_id,
        "from_at": from_at,
        "to_at": to_at,
        "operator_id": operator_id,
    })
    return [OperatorClosedTickets(operator_id, count) for operator_id, count in rows]


@dataclass(frozen=True)
class OperatorCSAT:
    average: Decimal
    positive_percent: Decimal
    rated_count: int


@dataclass(frozen=True)
class OperatorStats:
    operator_id: UUID
    closed_tickets: int
    avg_first_response_minutes: Decimal | None
    csat: OperatorCSAT | None
    sla_compliance_percent: Decimal | None


async def read_operator_stats(
    connection: AsyncConnection, *, company_id: UUID, from_at: datetime, to_at: datetime,
    operator_id: UUID | None = None,
) -> list[OperatorStats]:
    """Summarize workload, SLA and attributed ratings for company operators."""
    raise NotImplementedError
