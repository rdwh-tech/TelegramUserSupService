import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import test_database

from dashboard_queries import DashboardFilters, TicketOverview, read_ticket_overview
from database import company_transaction, create_db_engine
from ticket_state import TicketStatus

database_dsn = test_database.database_dsn

COMPANY = UUID(int=1200)
OTHER_COMPANY = UUID(int=1300)
OPERATOR = UUID(int=1900)
FROM = datetime(2026, 12, 8, 9, tzinfo=UTC)
TO = FROM + timedelta(hours=3)
EMPTY = TicketOverview(None, None, None, None, None)


def test_overview_counts_all_active_statuses_and_averages_completed_metrics(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                overview = await read_ticket_overview(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                )
            assert overview == TicketOverview(4, 3, 1, Decimal("8"), Decimal("42"))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_filters_by_status_and_the_operator_responsible_for_closed_tickets(
    database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_ticket_overview(
                    connection, company_id=COMPANY,
                    filters=DashboardFilters(FROM, TO, operator_id=OPERATOR),
                ) == TicketOverview(2, 1, 1, Decimal("8"), Decimal("42"))
                assert await read_ticket_overview(
                    connection, company_id=COMPANY,
                    filters=DashboardFilters(FROM, TO, status=TicketStatus.CLOSED, operator_id=OPERATOR),
                ) == TicketOverview(1, 0, 1, Decimal("12"), Decimal("42"))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_distinguishes_empty_period_from_a_ticket_without_sla_metrics(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_ticket_overview(
                    connection, company_id=COMPANY,
                    filters=DashboardFilters(TO + timedelta(days=1), TO + timedelta(days=2)),
                ) == EMPTY
                assert await read_ticket_overview(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, FROM),
                ) == TicketOverview(1, 1, 0, None, None)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_cannot_read_company_statistics_from_another_company_context(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, OTHER_COMPANY) as connection:
                assert await read_ticket_overview(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                ) == EMPTY
                assert await read_ticket_overview(
                    connection, company_id=OTHER_COMPANY, filters=DashboardFilters(FROM, TO),
                ) == TicketOverview(1, 0, 1, Decimal("100"), Decimal("200"))
        finally:
            await engine.dispose()

    asyncio.run(check())
