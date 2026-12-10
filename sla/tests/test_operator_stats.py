import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import test_database
from sqlalchemy import text

from database import company_transaction, create_db_engine
from operator_stats import (
    OperatorClosedTickets, OperatorCSAT, OperatorStats, read_operator_closed_tickets, read_operator_stats,
)

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

COMPANY = UUID(int=2100)
OTHER_COMPANY = UUID(int=2200)
L1 = UUID(int=2101)
L2 = UUID(int=2102)
ADMIN = UUID(int=2103)
FOREIGN_OPERATOR = UUID(int=2201)
FROM = datetime(2026, 12, 8, 9, tzinfo=UTC)
TO = FROM + timedelta(hours=3)


async def read_counts(dsn: str, *, caller: UUID = COMPANY, company: UUID = COMPANY,
                      start: datetime = FROM, end: datetime = TO,
                      operator: UUID | None = None) -> list[OperatorClosedTickets]:
    engine = create_db_engine(dsn)
    try:
        async with company_transaction(engine, caller) as connection:
            return await read_operator_closed_tickets(
                connection, company_id=company, from_at=start, to_at=end, operator_id=operator,
            )
    finally:
        await engine.dispose()


def test_count_credits_last_operator_and_keeps_operators_with_no_closed_tickets(database_dsn: str) -> None:
    assert asyncio.run(read_counts(database_dsn)) == [
        OperatorClosedTickets(L1, 2), OperatorClosedTickets(L2, 0),
    ]


def test_count_accepts_one_operator_and_includes_exact_period_boundary(database_dsn: str) -> None:
    assert asyncio.run(read_counts(database_dsn, operator=L1, start=TO, end=TO)) == [
        OperatorClosedTickets(L1, 1),
    ]


def test_count_excludes_admin_and_unknown_operator(database_dsn: str) -> None:
    assert asyncio.run(read_counts(database_dsn, operator=ADMIN)) == []
    assert asyncio.run(read_counts(database_dsn, operator=UUID(int=999))) == []


def test_count_uses_company_context_for_both_users_and_tickets(database_dsn: str) -> None:
    assert asyncio.run(read_counts(database_dsn, company=OTHER_COMPANY)) == []
    assert asyncio.run(read_counts(database_dsn, caller=OTHER_COMPANY, company=OTHER_COMPANY)) == [
        OperatorClosedTickets(FOREIGN_OPERATOR, 1),
    ]


def test_operator_stats_use_ticket_responsibility_and_attributed_rating_independently(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                async with connection.begin_nested() as savepoint:
                    await connection.execute(text("""
                        INSERT INTO analytics.ticket_rating_facts
                            (company_id, ticket_id, handled_by_operator_id, rated_at)
                        VALUES (:company_id, :ticket_id, :operator_id, :rated_at)
                    """), [
                        {"company_id": COMPANY, "ticket_id": UUID(int=ticket),
                         "operator_id": operator, "rated_at": TO + timedelta(hours=6)}
                        for ticket, operator in [(2111, L2), (2112, L1), (2113, L1)]
                    ])
                    assert await read_operator_stats(
                        connection, company_id=COMPANY, from_at=FROM, to_at=TO,
                    ) == [
                        OperatorStats(L1, 2, Decimal("8"), OperatorCSAT(Decimal("4"), Decimal("100"), 1), Decimal("33.3")),
                        OperatorStats(L2, 0, None, OperatorCSAT(Decimal("5"), Decimal("100"), 1), None),
                    ]
                    assert await read_operator_stats(
                        connection, company_id=COMPANY, from_at=FROM, to_at=TO, operator_id=L2,
                    ) == [OperatorStats(L2, 0, None, OperatorCSAT(Decimal("5"), Decimal("100"), 1), None)]
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_operator_stats_return_null_metrics_for_no_data_and_do_not_cross_company_context(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_operator_stats(
                    connection, company_id=COMPANY, from_at=TO, to_at=TO, operator_id=L2,
                ) == [OperatorStats(L2, 0, None, None, None)]
                assert await read_operator_stats(
                    connection, company_id=OTHER_COMPANY, from_at=FROM, to_at=TO,
                ) == []
        finally:
            await engine.dispose()

    asyncio.run(check())
