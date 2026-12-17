import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
import test_database
from sqlalchemy import text

from dashboard_queries import (
    DashboardFilters,
    DashboardGranularity,
    MetricChange,
    OverviewDynamics,
    read_dashboard_buckets,
    summarize_overview_dynamics,
)
from database import company_transaction, create_db_engine
from ticket_state import TicketStatus

database_dsn = test_database.database_dsn

COMPANY = UUID(int=1500)
FROM = datetime(2026, 12, 1, 0, 15, tzinfo=UTC)
TO = datetime(2027, 1, 2, 0, 5, tzinfo=UTC)


@pytest.mark.parametrize(
    ("granularity", "starts", "counts"),
    [
        ("day", ["2026-12-01", "2026-12-09", "2026-12-18", "2027-01-02"], [1, 2, 1, 2]),
        ("week", ["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-28"], [1, 2, 1, 2]),
        ("month", ["2026-12-01", "2027-01-01"], [4, 2]),
    ],
)
def test_dashboard_buckets_use_utc_and_only_the_selected_period(
    database_dsn: str, granularity: DashboardGranularity, starts: list[str], counts: list[int],
) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await connection.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
                buckets = await read_dashboard_buckets(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                    granularity=granularity,
                )
                assert [bucket.bucket_start for bucket in buckets] == [
                    datetime.fromisoformat(start).replace(tzinfo=UTC) for start in starts
                ]
                assert [bucket.tickets_count for bucket in buckets] == counts
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_compares_nonempty_intervals_independently_per_metric(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                buckets = await read_dashboard_buckets(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                    granularity="day",
                )
            assert summarize_overview_dynamics(buckets) == OverviewDynamics(
                tickets_count=MetricChange(1, 2, 1),
                avg_first_response_minutes=MetricChange(Decimal("10"), Decimal("30"), Decimal("20")),
                avg_resolution_minutes=None,
            )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_filtered_one_interval_and_empty_input_have_no_dynamics(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                buckets = await read_dashboard_buckets(
                    connection, company_id=COMPANY,
                    filters=DashboardFilters(FROM, TO, status=TicketStatus.WAITING_CLIENT),
                    granularity="day",
                )
                assert [bucket.tickets_count for bucket in buckets] == [1]
            assert summarize_overview_dynamics(buckets) == OverviewDynamics(None, None, None)
            assert summarize_overview_dynamics([]) == OverviewDynamics(None, None, None)
        finally:
            await engine.dispose()

    asyncio.run(check())
