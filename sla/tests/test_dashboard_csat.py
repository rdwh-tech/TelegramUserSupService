import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import test_database

from dashboard_queries import CSATDistribution, CSATScore, DashboardFilters, read_dashboard_csat
from database import company_transaction, create_db_engine

database_dsn = test_database.database_dsn

COMPANY = UUID(int=1400)
OPERATOR = UUID(int=1910)
FROM = datetime(2026, 12, 8, 9, tzinfo=UTC)
TO = FROM + timedelta(hours=3)


def test_csat_counts_and_shares_are_based_on_the_rated_cohort(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                report = await read_dashboard_csat(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                )
            assert report == CSATDistribution(
                average=Decimal("3.67"), positive_percent=Decimal("66.7"),
                rated_count=3, unrated_count=1,
                distribution=(
                    CSATScore(1, 0, Decimal("0")),
                    CSATScore(2, 1, Decimal("0.3333")),
                    CSATScore(3, 0, Decimal("0")),
                    CSATScore(4, 1, Decimal("0.3333")),
                    CSATScore(5, 1, Decimal("0.3333")),
                ),
            )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_csat_operator_filter_applies_to_rated_and_unrated_tickets(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                report = await read_dashboard_csat(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO, operator_id=OPERATOR),
                )
            assert report == CSATDistribution(
                average=Decimal("5"), positive_percent=Decimal("100"),
                rated_count=1, unrated_count=1,
                distribution=tuple(
                    CSATScore(score, int(score == 5), Decimal(int(score == 5))) for score in range(1, 6)
                ),
            )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_csat_distinguishes_unrated_tickets_from_an_empty_or_foreign_company_period(
    database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                report = await read_dashboard_csat(
                    connection, company_id=COMPANY, filters=DashboardFilters(TO, TO),
                )
                assert report == CSATDistribution(None, None, 0, 1, ())
                tomorrow = TO + timedelta(days=1)
                empty = await read_dashboard_csat(
                    connection, company_id=COMPANY, filters=DashboardFilters(tomorrow, tomorrow),
                )
                assert empty == CSATDistribution(None, None, 0, 0, ())
            async with company_transaction(engine, UUID(int=1300)) as connection:
                foreign = await read_dashboard_csat(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                )
                assert foreign == CSATDistribution(None, None, 0, 0, ())
        finally:
            await engine.dispose()

    asyncio.run(check())
