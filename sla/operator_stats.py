from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


_OPERATOR_FILTER = """
    operator.company_id = :company_id
    AND operator.role IN ('operator_l1', 'operator_l2')
    AND (CAST(:operator_id AS uuid) IS NULL OR operator.id = :operator_id)
"""


@dataclass(frozen=True)
class OperatorClosedTickets:
    operator_id: UUID
    closed_tickets: int


async def read_operator_closed_tickets(
    connection: AsyncConnection, *, company_id: UUID, from_at: datetime, to_at: datetime,
    operator_id: UUID | None = None,
) -> list[OperatorClosedTickets]:
    """Count closed tickets for one or all operators in the selected company."""
    rows = await connection.execute(text(f"""
        SELECT operator.id, count(ticket.id)
        FROM public.users AS operator
        LEFT JOIN public.tickets AS ticket
          ON ticket.company_id = operator.company_id
         AND ticket.last_operator_id = operator.id
         AND ticket.status = 'closed'
         AND ticket.created_at BETWEEN :from_at AND :to_at
        WHERE {_OPERATOR_FILTER}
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
    result = await connection.execute(text(f"""
        WITH ticket_period AS (
            SELECT id, status,
                   CASE WHEN status = 'closed' THEN last_operator_id
                        ELSE assigned_operator_id END AS operator_id
            FROM public.tickets
            WHERE company_id = :company_id AND created_at BETWEEN :from_at AND :to_at
        ),
        ticket_stats AS (
            SELECT ticket.operator_id,
                   count(*) FILTER (WHERE ticket.status = 'closed') AS closed_tickets,
                   avg(metrics.actual_frt_minutes) AS avg_first_response_minutes,
                   CASE WHEN count(metrics.ticket_id) > 0 THEN
                       round(100.0 * count(*) FILTER (WHERE metrics.is_sla_violated IS FALSE) / count(*), 1)
                   END AS sla_compliance_percent
            FROM ticket_period AS ticket
            LEFT JOIN public.ticket_sla_metrics AS metrics ON metrics.ticket_id = ticket.id
            GROUP BY ticket.operator_id
        ),
        rating_stats AS (
            SELECT fact.handled_by_operator_id AS operator_id,
                   round(avg(rating.score), 2) AS average,
                   round(100.0 * count(*) FILTER (WHERE rating.score IN (4, 5)) / count(*), 1) AS positive_percent,
                   count(*) AS rated_count
            FROM analytics.ticket_rating_facts AS fact
            JOIN ticket_period AS ticket ON ticket.id = fact.ticket_id
            JOIN public.ticket_ratings AS rating ON rating.ticket_id = fact.ticket_id
            WHERE fact.company_id = :company_id AND fact.handled_by_operator_id IS NOT NULL
            GROUP BY fact.handled_by_operator_id
        )
        SELECT operator.id AS operator_id, COALESCE(tickets.closed_tickets, 0) AS closed_tickets,
               tickets.avg_first_response_minutes, tickets.sla_compliance_percent,
               ratings.average, ratings.positive_percent, ratings.rated_count
        FROM public.users AS operator
        LEFT JOIN ticket_stats AS tickets ON tickets.operator_id = operator.id
        LEFT JOIN rating_stats AS ratings ON ratings.operator_id = operator.id
        WHERE {_OPERATOR_FILTER}
        ORDER BY operator.id
    """), {
        "company_id": company_id,
        "from_at": from_at,
        "to_at": to_at,
        "operator_id": operator_id,
    })
    return [
        OperatorStats(
            operator_id=row["operator_id"],
            closed_tickets=row["closed_tickets"],
            avg_first_response_minutes=row["avg_first_response_minutes"],
            csat=(
                OperatorCSAT(row["average"], row["positive_percent"], row["rated_count"])
                if row["rated_count"] is not None else None
            ),
            sla_compliance_percent=row["sla_compliance_percent"],
        )
        for row in result.mappings()
    ]
