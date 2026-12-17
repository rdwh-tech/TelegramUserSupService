import asyncio
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest
import test_database

from dashboard_queries import (
    DashboardFilters,
    DashboardGranularity,
    DashboardMetric,
    DashboardPoint,
    read_dashboard_timeseries,
)
from database import company_transaction, create_db_engine
from ticket_state import TicketStatus

database_dsn = test_database.database_dsn

COMPANY = UUID(int=1500)


def utc(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("metric", "value"),
    [
        ("tickets_created", 2),
        ("avg_first_response_minutes", Decimal("10")),
        ("avg_resolution_minutes", None),
    ],
)
def test_timeseries_distinguishes_empty_intervals_from_missing_metric_values(
    database_dsn: str, metric: DashboardMetric, value: int | Decimal | None,
) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        eastern = timezone(-timedelta(hours=5))
        try:
            async with company_transaction(engine, COMPANY) as connection:
                points = await read_dashboard_timeseries(
                    connection, company_id=COMPANY, granularity="day", metric=metric,
                    filters=DashboardFilters(
                        datetime(2026, 12, 6, 20, tzinfo=eastern),
                        datetime(2026, 12, 10, 12, tzinfo=eastern),
                    ),
                )
            assert points == [
                DashboardPoint(utc("2026-12-07"), None, 0),
                DashboardPoint(utc("2026-12-08"), None, 0),
                DashboardPoint(utc("2026-12-09"), value, 2),
                DashboardPoint(utc("2026-12-10"), None, 0),
            ]
            assert all(point.bucket_start.tzinfo is UTC for point in points)
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("granularity", "start", "end", "expected"),
    [
        (
            "week", "2026-12-01", "2027-01-03",
            [("2026-11-30", 2), ("2026-12-07", 2), ("2026-12-14", 1), ("2026-12-21", 0), ("2026-12-28", 3)],
        ),
        (
            "month", "2026-11-25", "2027-02-01",
            [("2026-11-01", 0), ("2026-12-01", 5), ("2027-01-01", 3), ("2027-02-01", 0)],
        ),
    ],
)
def test_timeseries_fills_week_and_month_intervals_across_the_year_boundary(
    database_dsn: str, granularity: DashboardGranularity,
    start: str, end: str, expected: list[tuple[str, int]],
) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                points = await read_dashboard_timeseries(
                    connection, company_id=COMPANY, granularity=granularity, metric="tickets_created",
                    filters=DashboardFilters(utc(start), utc(end)),
                )
            assert points == [DashboardPoint(utc(day), count or None, count) for day, count in expected]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_timeseries_includes_an_exact_bound_and_applies_status_filter(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        instant = utc("2026-12-09T09:00")
        try:
            async with company_transaction(engine, COMPANY) as connection:
                found = await read_dashboard_timeseries(
                    connection, company_id=COMPANY, granularity="day", metric="tickets_created",
                    filters=DashboardFilters(instant, instant, status=TicketStatus.WAITING_CLIENT),
                )
                excluded = await read_dashboard_timeseries(
                    connection, company_id=COMPANY, granularity="day", metric="tickets_created",
                    filters=DashboardFilters(instant, instant, status=TicketStatus.NEW),
                )
            assert found == [DashboardPoint(utc("2026-12-09"), 1, 1)]
            assert excluded == [DashboardPoint(utc("2026-12-09"), None, 0)]
        finally:
            await engine.dispose()

    asyncio.run(check())
