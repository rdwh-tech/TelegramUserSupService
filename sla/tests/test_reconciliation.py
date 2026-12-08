import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
import test_database
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from database import company_transaction, create_db_engine
from reconciliation import ReconciliationCandidate, find_tickets_to_reconcile, reconcile_company
from test_database import insert_ticket_state

database_dsn = test_database.database_dsn

COMPANY = UUID(int=100)
OTHER_COMPANY = UUID(int=200)
WATERMARK = datetime(2026, 12, 8, 10, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
CHANGED_AT = WATERMARK + MINUTE


@pytest.fixture
def reconciliation_dsn(database_dsn: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SLA_DB_DSN", database_dsn)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "heads")
    return database_dsn


def test_reconciliation_pages_include_changes_and_missing_state_without_skipping_ties(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                for ticket_number in (102, 103, 104):
                    await insert_ticket_state(connection, COMPANY, WATERMARK, ticket_id=UUID(int=ticket_number))

                first_page = await find_tickets_to_reconcile(
                    connection, company_id=COMPANY, watermark=WATERMARK, through=CHANGED_AT, limit=2,
                )
                assert first_page == [
                    ReconciliationCandidate(UUID(int=101), WATERMARK - 2 * MINUTE),
                    ReconciliationCandidate(UUID(int=104), CHANGED_AT),
                ]
                second_page = await find_tickets_to_reconcile(
                    connection, company_id=COMPANY, watermark=WATERMARK, through=CHANGED_AT,
                    after=first_page[-1], limit=2,
                )
                assert second_page == [ReconciliationCandidate(UUID(int=105), CHANGED_AT)]
                assert await find_tickets_to_reconcile(
                    connection, company_id=COMPANY, watermark=WATERMARK, through=CHANGED_AT,
                    after=second_page[-1], limit=2,
                ) == []
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_initial_reconciliation_reads_existing_states_and_keeps_company_context(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        try:
            async with company_transaction(engine, OTHER_COMPANY) as connection:
                await insert_ticket_state(
                    connection, OTHER_COMPANY, WATERMARK, ticket_id=UUID(int=201),
                )
                assert await find_tickets_to_reconcile(
                    connection, company_id=OTHER_COMPANY, watermark=None, through=WATERMARK, limit=10,
                ) == [ReconciliationCandidate(UUID(int=201), WATERMARK)]
                assert await find_tickets_to_reconcile(
                    connection, company_id=COMPANY, watermark=None, through=CHANGED_AT, limit=10,
                ) == []
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize("limit", [0, -1])
def test_reconciliation_requires_a_positive_page_size(reconciliation_dsn: str, limit: int) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                with pytest.raises(ValueError, match="limit must be positive"):
                    await find_tickets_to_reconcile(
                        connection, company_id=COMPANY, watermark=None, through=CHANGED_AT, limit=limit,
                    )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_reconcile_company_advances_its_checkpoint_after_all_pages(reconciliation_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        company_id = UUID(int=300)
        end = WATERMARK + 3 * MINUTE
        seen = []

        async def restore(connection: AsyncConnection, candidate: ReconciliationCandidate) -> None:
            seen.append(candidate.ticket_id)
            await insert_ticket_state(
                connection, company_id, candidate.updated_at, ticket_id=candidate.ticket_id,
            )

        try:
            assert await reconcile_company(
                engine, company_id=company_id, through=end, page_size=1, restore_ticket=restore,
            ) == 2
            assert await reconcile_company(
                engine, company_id=company_id, through=end, page_size=1, restore_ticket=restore,
            ) == 0
            assert await reconcile_company(
                engine, company_id=company_id, through=WATERMARK, page_size=1, restore_ticket=restore,
            ) == 0
            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(text("""
                    SELECT value FROM analytics.sync_state WHERE key = :key
                """), {"key": f"tickets_watermark:{company_id}"}) == end
            assert seen == [UUID(int=301), UUID(int=302)]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_reconcile_company_rolls_back_restoration_and_keeps_checkpoint_on_failure(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        company_id = UUID(int=400)
        key = f"tickets_watermark:{company_id}"

        async def restore(connection: AsyncConnection, candidate: ReconciliationCandidate) -> None:
            if candidate.ticket_id == UUID(int=402):
                raise InterruptedError("second page failed")
            await insert_ticket_state(
                connection, company_id, candidate.updated_at, ticket_id=candidate.ticket_id,
            )

        try:
            async with company_transaction(engine, company_id) as connection:
                await connection.execute(text("""
                    INSERT INTO analytics.sync_state (key, value) VALUES (:key, :value)
                """), {"key": key, "value": WATERMARK})

            with pytest.raises(InterruptedError, match="second page failed"):
                await reconcile_company(
                    engine, company_id=company_id, through=WATERMARK + 3 * MINUTE,
                    page_size=1, restore_ticket=restore,
                )

            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(text("""
                    SELECT value FROM analytics.sync_state WHERE key = :key
                """), {"key": key}) == WATERMARK
                assert await connection.scalar(text("""
                    SELECT count(*) FROM analytics.ticket_state WHERE company_id = :company_id
                """), {"company_id": company_id}) == 0
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_reconcile_company_skips_a_pass_when_another_worker_holds_the_lock(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        company_id = UUID(int=500)

        async def unexpected(connection: AsyncConnection, candidate: ReconciliationCandidate) -> None:
            pytest.fail("A concurrent worker must not handle a ticket in the same company")

        async def restore(connection: AsyncConnection, candidate: ReconciliationCandidate) -> None:
            assert candidate.ticket_id == UUID(int=501)
            assert await reconcile_company(
                engine, company_id=company_id, through=CHANGED_AT, page_size=1,
                restore_ticket=unexpected,
            ) == 0

        try:
            assert await reconcile_company(
                engine, company_id=company_id, through=CHANGED_AT, page_size=1,
                restore_ticket=restore,
            ) == 1
        finally:
            await engine.dispose()

    asyncio.run(asyncio.wait_for(check(), timeout=10))
