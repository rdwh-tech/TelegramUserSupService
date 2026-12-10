import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import test_database

from database import company_transaction, create_db_engine
from operator_stats import OperatorClosedTickets, read_operator_closed_tickets

database_dsn = test_database.database_dsn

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
