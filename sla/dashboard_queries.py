from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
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
class CSATOverview:
    average: Decimal | None = None
    positive_percent: Decimal | None = None
    rated_count: int = 0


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
    fcr_percent: Decimal | None = None
    csat: CSATOverview = CSATOverview()


async def read_ticket_overview(
    connection: AsyncConnection, *, company_id: UUID, filters: DashboardFilters,
) -> TicketOverview:
    """Summarize tickets and their recorded metrics for the selected cohort."""
    result = await connection.execute(text("""
        WITH cohort AS (
            SELECT ticket.id, ticket.status, ticket.escalated_at
            FROM public.tickets AS ticket
            WHERE ticket.company_id = :company_id
              AND ticket.created_at BETWEEN :from_at AND :to_at
              AND (
                  CAST(:status AS public.ticket_status) IS NULL
                  OR ticket.status = CAST(:status AS public.ticket_status)
              )
              AND (
                  CAST(:operator_id AS uuid) IS NULL
                  OR CASE WHEN ticket.status = 'closed'
                          THEN ticket.last_operator_id ELSE ticket.assigned_operator_id END = :operator_id
              )
        )
        SELECT
            NULLIF(count(*), 0) AS total_tickets,
            CASE WHEN count(*) > 0
                THEN count(*) FILTER (WHERE cohort.status IN ('new', 'in_progress', 'waiting_client'))
            END AS active_tickets,
            CASE WHEN count(*) > 0
                THEN count(*) FILTER (WHERE cohort.status = 'closed')
            END AS closed_tickets,
            avg(metrics.actual_frt_minutes) AS avg_first_response_minutes,
            avg(metrics.actual_ttr_minutes) AS avg_resolution_minutes,
            (
                SELECT avg(wait.wait_minutes)
                FROM analytics.response_times AS wait
                JOIN cohort AS wait_ticket ON wait_ticket.id = wait.ticket_id
                WHERE wait.company_id = :company_id AND wait.answered_at IS NOT NULL
            ) AS avg_response_minutes,
            CASE WHEN count(metrics.ticket_id) > 0
                THEN count(*) FILTER (WHERE metrics.is_sla_violated IS TRUE)
            END AS sla_violations_count,
            CASE WHEN count(metrics.ticket_id) > 0
                THEN 100.0 * count(*) FILTER (WHERE metrics.is_sla_violated IS FALSE) / count(*)
            END AS sla_compliance_percent,
            round(
                100.0 * count(*) FILTER (
                    WHERE cohort.status = 'closed' AND cohort.escalated_at IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM public.ticket_cycles AS cycle
                          WHERE cycle.ticket_id = cohort.id AND cycle.escalated_at IS NOT NULL
                      )
                ) / NULLIF(count(*) FILTER (WHERE cohort.status = 'closed'), 0),
                1
            ) AS fcr_percent,
            round(avg(rating.score), 2) AS csat_average,
            round(
                100.0 * count(*) FILTER (WHERE rating.score IN (4, 5))
                    / NULLIF(count(rating.score), 0),
                1
            ) AS csat_positive_percent,
            count(rating.score) AS csat_rated_count
        FROM cohort
        LEFT JOIN public.ticket_sla_metrics AS metrics ON metrics.ticket_id = cohort.id
        LEFT JOIN public.ticket_ratings AS rating ON rating.ticket_id = cohort.id
    """), {
        "company_id": company_id,
        "from_at": filters.from_at,
        "to_at": filters.to_at,
        "status": filters.status.value if filters.status is not None else None,
        "operator_id": filters.operator_id,
    })
    overview = dict(result.mappings().one())
    csat = CSATOverview(
        average=overview.pop("csat_average"),
        positive_percent=overview.pop("csat_positive_percent"),
        rated_count=overview.pop("csat_rated_count"),
    )
    return TicketOverview(**overview, csat=csat)


type DashboardGranularity = Literal["day", "week", "month"]


@dataclass(frozen=True)
class DashboardBucket:
    bucket_start: datetime
    tickets_count: int
    avg_first_response_minutes: Decimal | None
    avg_resolution_minutes: Decimal | None


@dataclass(frozen=True)
class MetricChange:
    start: int | Decimal
    end: int | Decimal
    delta: int | Decimal


@dataclass(frozen=True)
class OverviewDynamics:
    tickets_count: MetricChange | None
    avg_first_response_minutes: MetricChange | None
    avg_resolution_minutes: MetricChange | None


async def read_dashboard_buckets(
    connection: AsyncConnection, *, company_id: UUID,
    filters: DashboardFilters, granularity: DashboardGranularity,
) -> list[DashboardBucket]:
    """Group tickets and their recorded metrics into nonempty UTC intervals."""
    raise NotImplementedError


def summarize_overview_dynamics(buckets: list[DashboardBucket]) -> OverviewDynamics:
    """Compare the first and last interval with a value for each metric."""
    raise NotImplementedError
