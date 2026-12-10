import asyncio
from datetime import timedelta
from uuid import UUID

import test_database
from sqlalchemy import text
from test_deadline_processing import COMPANY, START, seed_ticket

from database import company_transaction, create_db_engine
from ticket_sla_queries import read_saved_ticket_statuses

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

FIRST_TICKET = UUID(int=3001)
SECOND_TICKET = UUID(int=3002)
FOREIGN_TICKET = UUID(int=3003)
ORPHANED_STATE_ID = UUID(int=3004)
UNPROCESSED_TICKET = UUID(int=3005)
MISSING_TICKET = UUID(int=3999)
OTHER_COMPANY = UUID(int=2)


def test_reads_requested_statuses_using_one_calculation_time(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        now = START + timedelta(minutes=12)
        response_time = START + timedelta(minutes=6)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, FIRST_TICKET)
                await seed_ticket(connection, SECOND_TICKET, first_response_at=response_time)
                statuses = await read_saved_ticket_statuses(
                    connection, company_id=COMPANY, now=now,
                    ticket_ids=[FIRST_TICKET, UNPROCESSED_TICKET, MISSING_TICKET, SECOND_TICKET, FIRST_TICKET],
                )
                assert set(statuses) == {FIRST_TICKET, SECOND_TICKET}
                assert {status["calculated_at"] for status in statuses.values()} == {now}
                assert statuses[FIRST_TICKET]["sla_status"] == "breached"
                assert statuses[FIRST_TICKET]["frt"]["remaining_working_minutes"] == 0
                assert statuses[SECOND_TICKET]["frt"]["actual_minutes"] == 6
                assert statuses[SECOND_TICKET]["ttr"]["remaining_working_minutes"] == 8

                assert await connection.scalar(text("""
                    SELECT count(*) FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": FIRST_TICKET}) == 0
                await connection.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_ignores_saved_state_without_visible_public_ticket(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, FOREIGN_TICKET)
                await seed_ticket(connection, ORPHANED_STATE_ID)
                assert await read_saved_ticket_statuses(
                    connection, company_id=COMPANY, now=START + timedelta(minutes=1),
                    ticket_ids=[FOREIGN_TICKET, ORPHANED_STATE_ID],
                ) == {}
                await connection.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_explicit_company_must_agree_with_transaction_context(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, FIRST_TICKET)
                now = START + timedelta(minutes=1)
                assert await read_saved_ticket_statuses(
                    connection, company_id=OTHER_COMPANY, now=now, ticket_ids=[FIRST_TICKET],
                ) == {}
                await connection.execute(
                    text("SELECT set_config('app.current_company_id', :company_id, true)"),
                    {"company_id": str(OTHER_COMPANY)},
                )
                assert await read_saved_ticket_statuses(
                    connection, company_id=COMPANY, now=now, ticket_ids=[FIRST_TICKET],
                ) == {}
                await connection.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_empty_batch_returns_no_statuses(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert await read_saved_ticket_statuses(
                    connection, company_id=COMPANY, now=START, ticket_ids=[],
                ) == {}
        finally:
            await engine.dispose()

    asyncio.run(check())
