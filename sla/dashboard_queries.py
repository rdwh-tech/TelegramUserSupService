from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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


_TICKET_COHORT = """
    SELECT ticket.id, ticket.status, ticket.escalated_at, ticket.created_at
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
"""


_CSAT_FIELDS = """
    round(avg(rating.score), 2) AS csat_average,
    round(
        100.0 * count(*) FILTER (WHERE rating.score IN (4, 5))
            / NULLIF(count(rating.score), 0),
        1
    ) AS csat_positive_percent,
    count(rating.score) AS csat_rated_count
"""


def _cohort_parameters(company_id: UUID, filters: DashboardFilters) -> dict[str, object]:
    return {
        "company_id": company_id,
        "from_at": filters.from_at,
        "to_at": filters.to_at,
        "status": filters.status.value if filters.status is not None else None,
        "operator_id": filters.operator_id,
    }


async def read_ticket_overview(
    connection: AsyncConnection, *, company_id: UUID, filters: DashboardFilters,
) -> TicketOverview:
    """Summarize tickets and their recorded metrics for the selected cohort."""
    result = await connection.execute(text(f"""
        WITH cohort AS ({_TICKET_COHORT})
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
            {_CSAT_FIELDS}
        FROM cohort
        LEFT JOIN public.ticket_sla_metrics AS metrics ON metrics.ticket_id = cohort.id
        LEFT JOIN public.ticket_ratings AS rating ON rating.ticket_id = cohort.id
    """), _cohort_parameters(company_id, filters))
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
    result = await connection.execute(text(f"""
        WITH cohort AS ({_TICKET_COHORT})
        SELECT date_trunc(:granularity, cohort.created_at, 'UTC') AS bucket_start,
               count(*) AS tickets_count,
               avg(metrics.actual_frt_minutes) AS avg_first_response_minutes,
               avg(metrics.actual_ttr_minutes) AS avg_resolution_minutes
        FROM cohort
        LEFT JOIN public.ticket_sla_metrics AS metrics ON metrics.ticket_id = cohort.id
        GROUP BY bucket_start
        ORDER BY bucket_start
    """), {**_cohort_parameters(company_id, filters), "granularity": granularity})
    return [
        DashboardBucket(
            bucket_start=start.astimezone(UTC), tickets_count=count,
            avg_first_response_minutes=frt, avg_resolution_minutes=ttr,
        )
        for start, count, frt, ttr in result
    ]


def summarize_overview_dynamics(buckets: list[DashboardBucket]) -> OverviewDynamics:
    """Compare the first and last interval with a value for each metric."""
    return OverviewDynamics(
        tickets_count=_metric_change(bucket.tickets_count for bucket in buckets),
        avg_first_response_minutes=_metric_change(bucket.avg_first_response_minutes for bucket in buckets),
        avg_resolution_minutes=_metric_change(bucket.avg_resolution_minutes for bucket in buckets),
    )


def _metric_change(values: Iterable[int | Decimal | None]) -> MetricChange | None:
    measured = [value for value in values if value is not None]
    if len(measured) < 2:
        return None
    start, end = measured[0], measured[-1]
    return MetricChange(start, end, end - start)


type DashboardMetric = Literal[
    "tickets_created", "avg_first_response_minutes", "avg_resolution_minutes"
]


@dataclass(frozen=True)
class DashboardPoint:
    bucket_start: datetime
    value: int | Decimal | None
    count: int


async def read_dashboard_timeseries(
    connection: AsyncConnection, *, company_id: UUID, filters: DashboardFilters,
    granularity: DashboardGranularity, metric: DashboardMetric,
) -> list[DashboardPoint]:
    """Build a dense UTC series for the requested dashboard metric."""
    buckets = await read_dashboard_buckets(
        connection, company_id=company_id, filters=filters, granularity=granularity,
    )
    by_start = {bucket.bucket_start: bucket for bucket in buckets}
    start = _series_bucket_start(filters.from_at, granularity)
    end = _series_bucket_start(filters.to_at, granularity)
    points: list[DashboardPoint] = []
    while start <= end:
        bucket = by_start.get(start)
        if bucket is None:
            points.append(DashboardPoint(start, None, 0))
        else:
            match metric:
                case "tickets_created":
                    value = bucket.tickets_count
                case "avg_first_response_minutes":
                    value = bucket.avg_first_response_minutes
                case "avg_resolution_minutes":
                    value = bucket.avg_resolution_minutes
            points.append(DashboardPoint(start, value, bucket.tickets_count))

        if start == end:
            break
        start = _next_series_bucket(start, granularity)
    return points


def _series_bucket_start(instant: datetime, granularity: DashboardGranularity) -> datetime:
    start = instant.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    if granularity == "month":
        return start.replace(day=1)
    if granularity == "week":
        return start - timedelta(days=start.weekday())
    return start


def _next_series_bucket(start: datetime, granularity: DashboardGranularity) -> datetime:
    if granularity == "month":
        if start.month == 12:
            return start.replace(year=start.year + 1, month=1)
        return start.replace(month=start.month + 1)
    return start + timedelta(days=7 if granularity == "week" else 1)


@dataclass(frozen=True)
class CSATScore:
    score: int
    count: int
    share: Decimal


@dataclass(frozen=True)
class CSATDistribution:
    average: Decimal | None
    positive_percent: Decimal | None
    rated_count: int
    unrated_count: int
    distribution: tuple[CSATScore, ...]


async def read_dashboard_csat(
    connection: AsyncConnection, *, company_id: UUID, filters: DashboardFilters,
) -> CSATDistribution:
    """Summarize rated and unrated tickets and distribute scores for the selected cohort."""
    result = await connection.execute(text(f"""
        WITH cohort AS ({_TICKET_COHORT}),
        cohort_ratings AS (
            SELECT rating.score
            FROM cohort LEFT JOIN public.ticket_ratings AS rating ON rating.ticket_id = cohort.id
        ),
        summary AS (
            SELECT {_CSAT_FIELDS},
                   count(*) FILTER (WHERE rating.score IS NULL) AS unrated_count
            FROM cohort_ratings AS rating
        ),
        score_counts AS (
            SELECT score, count(*) AS score_count
            FROM cohort_ratings
            WHERE score IS NOT NULL
            GROUP BY score
        )
        SELECT summary.*, scale.score, COALESCE(score_counts.score_count, 0) AS score_count,
               round(
                   COALESCE(score_counts.score_count, 0)::numeric / NULLIF(summary.csat_rated_count, 0),
                   4
               ) AS share
        FROM summary
        LEFT JOIN generate_series(1, 5) AS scale(score) ON summary.csat_rated_count > 0
        LEFT JOIN score_counts ON score_counts.score = scale.score
        ORDER BY scale.score
    """), _cohort_parameters(company_id, filters))
    rows = result.mappings().all()
    summary = rows[0]
    return CSATDistribution(
        average=summary["csat_average"],
        positive_percent=summary["csat_positive_percent"],
        rated_count=summary["csat_rated_count"],
        unrated_count=summary["unrated_count"],
        distribution=tuple(
            CSATScore(score=row["score"], count=row["score_count"], share=row["share"])
            for row in rows
            if row["score"] is not None
        ),
    )
