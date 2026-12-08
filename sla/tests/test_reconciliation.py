import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
import test_database
from alembic import command
from alembic.config import Config

from database import company_transaction, create_db_engine
from reconciliation import ReconciliationCandidate, find_tickets_to_reconcile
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
