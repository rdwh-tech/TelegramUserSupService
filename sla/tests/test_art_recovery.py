import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import test_reconciliation
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from art_recovery import restore_response_waits
from database import company_transaction, create_db_engine
from reconciliation import ReconciliationCandidate
from ticket_recovery import reconcile_company_ticket_state, restore_missing_ticket_state

database_dsn = test_reconciliation.database_dsn
reconciliation_dsn = test_reconciliation.reconciliation_dsn

COMPANY = UUID(int=900)
TICKET = UUID(int=901)
START = datetime(2026, 12, 8, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
FIRST_WAIT = UUID(int=803)
SECOND_WAIT = UUID(int=804)
UNANSWERED_WAIT = UUID(int=808)


async def read_waits(connection: AsyncConnection) -> list:
    rows = await connection.execute(text("""
        SELECT client_message_id, answered_at, wait_minutes FROM analytics.response_times
        WHERE ticket_id = :ticket_id ORDER BY client_message_at
    """), {"ticket_id": TICKET})
    return rows.all()


def test_art_recovery_uses_the_nearest_strictly_later_operator_reply_once(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        through = START + 6 * MINUTE
        candidate = ReconciliationCandidate(TICKET, START)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                async with connection.begin_nested() as savepoint:
                    await restore_missing_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=through,
                    )
                    await connection.execute(text("""
                        INSERT INTO analytics.response_times
                            (company_id, ticket_id, client_message_id, client_message_at, answered_at, wait_minutes)
                        VALUES (:company_id, :ticket_id, :message_id, :sent_at, :answered_at, 3)
                    """), {
                        "company_id": COMPANY, "ticket_id": TICKET, "message_id": FIRST_WAIT,
                        "sent_at": START + 2 * MINUTE, "answered_at": START + 5 * MINUTE,
                    })

                    assert await restore_response_waits(
                        connection, company_id=COMPANY, ticket_id=TICKET, through=through,
                    ) == 3
                    assert await restore_response_waits(
                        connection, company_id=COMPANY, ticket_id=TICKET, through=through,
                    ) == 0
                    assert await read_waits(connection) == [
                        (FIRST_WAIT, START + 3 * MINUTE, 1),
                        (SECOND_WAIT, START + 5 * MINUTE, 2),
                        (UNANSWERED_WAIT, None, None),
                    ]
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_full_pass_recovers_message_after_the_watermark_without_a_ticket_update(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        try:
            assert await reconcile_company_ticket_state(
                engine, company_id=COMPANY, through=START + 6 * MINUTE, page_size=1,
            ) == 1
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_waits(connection) == [
                    (FIRST_WAIT, START + 3 * MINUTE, 1),
                    (SECOND_WAIT, START + 5 * MINUTE, 2),
                    (UNANSWERED_WAIT, None, None),
                ]

            assert await reconcile_company_ticket_state(
                engine, company_id=COMPANY, through=START + 7 * MINUTE, page_size=1,
            ) == 1
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_waits(connection) == [
                    (FIRST_WAIT, START + 3 * MINUTE, 1),
                    (SECOND_WAIT, START + 5 * MINUTE, 2),
                    (UNANSWERED_WAIT, START + 7 * MINUTE, 1),
                ]
        finally:
            await engine.dispose()

    asyncio.run(check())
