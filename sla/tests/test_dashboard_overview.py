import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import test_database
from sqlalchemy import text

from dashboard_queries import CSATOverview, DashboardFilters, TicketOverview, read_ticket_overview
from database import company_transaction, create_db_engine
from ticket_state import TicketStatus

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

COMPANY = UUID(int=1200)
OTHER_COMPANY = UUID(int=1300)
OPERATOR = UUID(int=1900)
FROM = datetime(2026, 12, 8, 9, tzinfo=UTC)
TO = FROM + timedelta(hours=3)
EMPTY = TicketOverview(None, None, None, None, None)


def test_overview_counts_all_active_statuses_and_averages_completed_metrics(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                overview = await read_ticket_overview(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                )
            assert overview == TicketOverview(4, 3, 1, Decimal("8"), Decimal("42"), None, 1, Decimal("50"), fcr_percent=Decimal("100"))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_filters_by_status_and_the_operator_responsible_for_closed_tickets(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_ticket_overview(
                    connection, company_id=COMPANY,
                    filters=DashboardFilters(FROM, TO, operator_id=OPERATOR),
                ) == TicketOverview(2, 1, 1, Decimal("8"), Decimal("42"), None, 0, Decimal("100"), fcr_percent=Decimal("100"))
                assert await read_ticket_overview(
                    connection, company_id=COMPANY,
                    filters=DashboardFilters(FROM, TO, status=TicketStatus.CLOSED, operator_id=OPERATOR),
                ) == TicketOverview(1, 0, 1, Decimal("12"), Decimal("42"), None, 0, Decimal("100"), fcr_percent=Decimal("100"))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_distinguishes_empty_period_from_a_ticket_without_sla_metrics(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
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


def test_overview_cannot_read_company_statistics_from_another_company_context(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, OTHER_COMPANY) as connection:
                assert await read_ticket_overview(
                    connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                ) == EMPTY
                assert await read_ticket_overview(
                    connection, company_id=OTHER_COMPANY, filters=DashboardFilters(FROM, TO),
                ) == TicketOverview(1, 0, 1, Decimal("100"), Decimal("200"), None, 0, Decimal("100"), fcr_percent=Decimal("100"))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_averages_answered_waits_without_multiplying_tickets(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                async with connection.begin_nested() as savepoint:
                    # Waits belong to the cohort by the ticket's creation time,
                    # even when the answer comes after the reporting period.
                    sent_at = TO + timedelta(minutes=5)
                    await connection.execute(text("""
                        INSERT INTO analytics.response_times (
                            company_id, ticket_id, client_message_id,
                            client_message_at, answered_at, wait_minutes
                        ) VALUES (
                            :company_id, :ticket_id, :client_message_id,
                            :client_message_at, :answered_at, :wait_minutes
                        )
                    """), [
                        {
                            "company_id": COMPANY, "ticket_id": UUID(int=ticket),
                            "client_message_id": uuid4(), "client_message_at": sent_at,
                            "answered_at": sent_at + timedelta(minutes=minutes) if minutes else None,
                            "wait_minutes": minutes,
                        }
                        for ticket, minutes in [(1202, 2), (1202, 8), (1203, 8), (1203, None), (1205, 90)]
                    ])

                    report = await read_ticket_overview(
                        connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO),
                    )
                    assert report.total_tickets == 4
                    assert report.avg_first_response_minutes == Decimal("8")
                    assert report.avg_response_minutes == Decimal("6")
                    assert report.sla_violations_count == 1
                    assert report.sla_compliance_percent == Decimal("50")

                    operator = await read_ticket_overview(
                        connection, company_id=COMPANY, filters=DashboardFilters(FROM, TO, operator_id=OPERATOR),
                    )
                    assert operator.avg_response_minutes == Decimal("5")
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_overview_fcr_accounts_for_escalation_before_reopening(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = UUID(int=1400)
        try:
            async with company_transaction(engine, company_id) as connection:
                report = await read_ticket_overview(
                    connection, company_id=company_id, filters=DashboardFilters(FROM, TO),
                )
                assert report.closed_tickets == 2
                assert report.fcr_percent == Decimal("50")

                active = await read_ticket_overview(
                    connection, company_id=company_id,
                    filters=DashboardFilters(FROM, TO, status=TicketStatus.IN_PROGRESS),
                )
                assert active.fcr_percent is None
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("status", "average", "positive_percent", "rated_count"),
    [
        (None, Decimal("3.67"), Decimal("66.7"), 3),
        (TicketStatus.CLOSED, Decimal("4.50"), Decimal("100"), 2),
        (TicketStatus.NEW, None, None, 0),
    ],
)
def test_overview_csat_uses_only_rated_tickets_from_the_filtered_cohort(
    migrated_database_dsn: str,
    status: TicketStatus | None,
    average: Decimal | None,
    positive_percent: Decimal | None,
    rated_count: int,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = UUID(int=1400)
        try:
            async with company_transaction(engine, company_id) as connection:
                report = await read_ticket_overview(
                    connection, company_id=company_id, filters=DashboardFilters(FROM, TO, status=status),
                )
            assert report.csat == CSATOverview(average, positive_percent, rated_count)
        finally:
            await engine.dispose()

    asyncio.run(check())
