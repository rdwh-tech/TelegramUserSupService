import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import test_database

from database import company_transaction, create_db_engine
from deadline_scheduler import claim_due_tickets
from test_database import insert_ticket_state

# Reuse the database fixtures registered by pytest in this module.
database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

NOW = datetime(2026, 12, 8, 10, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def test_claim_due_tickets_orders_and_limits_the_batch(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        try:
            async with company_transaction(engine, company_id) as connection:
                await insert_ticket_state(connection, company_id, NOW, NOW + MINUTE)
                await insert_ticket_state(connection, company_id, NOW)
                tied_first = await insert_ticket_state(connection, company_id, NOW, NOW)
                tied_second = await insert_ticket_state(connection, company_id, NOW, NOW)
                oldest = await insert_ticket_state(connection, company_id, NOW, NOW - MINUTE)

                assert await claim_due_tickets(
                    connection, company_id=company_id, now=NOW, limit=2,
                ) == [oldest, min(tied_first, tied_second)]
                assert await claim_due_tickets(
                    connection, company_id=company_id, now=NOW, limit=10,
                ) == [oldest, *sorted((tied_first, tied_second))]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_claim_due_tickets_only_returns_rows_for_the_company(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        first_company, second_company = uuid4(), uuid4()
        try:
            async with company_transaction(engine, second_company) as connection:
                await insert_ticket_state(connection, second_company, NOW, NOW - MINUTE)
            async with company_transaction(engine, first_company) as connection:
                own_id = await insert_ticket_state(connection, first_company, NOW, NOW)
                assert await claim_due_tickets(
                    connection, company_id=first_company, now=NOW, limit=10,
                ) == [own_id]
                assert await claim_due_tickets(
                    connection, company_id=second_company, now=NOW, limit=10,
                ) == []
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_claim_due_tickets_skips_locks_and_recovers_after_rollback(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        try:
            async with company_transaction(engine, company_id) as connection:
                first = await insert_ticket_state(connection, company_id, NOW, NOW - MINUTE)
                second = await insert_ticket_state(connection, company_id, NOW, NOW)

            with pytest.raises(InterruptedError, match="simulate worker failure"):
                async with company_transaction(engine, company_id) as first_worker:
                    assert await claim_due_tickets(
                        first_worker, company_id=company_id, now=NOW, limit=1,
                    ) == [first]
                    async with company_transaction(engine, company_id) as second_worker:
                        assert await claim_due_tickets(
                            second_worker, company_id=company_id, now=NOW, limit=2,
                        ) == [second]
                        async with company_transaction(engine, company_id) as third_worker:
                            assert await claim_due_tickets(
                                third_worker, company_id=company_id, now=NOW, limit=2,
                            ) == []
                    raise InterruptedError("simulate worker failure")

            async with company_transaction(engine, company_id) as connection:
                assert await claim_due_tickets(
                    connection, company_id=company_id, now=NOW, limit=2,
                ) == [first, second]
        finally:
            await engine.dispose()

    asyncio.run(asyncio.wait_for(check(), timeout=10))


@pytest.mark.parametrize("limit", [0, -1])
def test_claim_due_tickets_rejects_non_positive_limits(
    migrated_database_dsn: str, limit: int,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        try:
            async with company_transaction(engine, company_id) as connection:
                with pytest.raises(ValueError, match="limit"):
                    await claim_due_tickets(connection, company_id=company_id, now=NOW, limit=limit)
        finally:
            await engine.dispose()

    asyncio.run(check())
