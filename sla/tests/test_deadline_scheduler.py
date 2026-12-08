import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import test_database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from database import company_transaction, create_db_engine
from deadline_scheduler import claim_due_tickets, process_due_batch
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


async def read_next_check(connection: AsyncConnection, ticket_id: UUID) -> datetime | None:
    result = await connection.execute(
        text("SELECT next_check_at FROM analytics.ticket_state WHERE ticket_id = :ticket_id"),
        {"ticket_id": ticket_id},
    )
    return result.scalar_one()


def test_process_due_batch_reschedules_tickets_or_removes_them_from_the_queue(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        seen = []
        try:
            async with company_transaction(engine, company_id) as connection:
                first = await insert_ticket_state(connection, company_id, NOW, NOW - MINUTE)
                second = await insert_ticket_state(connection, company_id, NOW, NOW)
                third = await insert_ticket_state(connection, company_id, NOW, NOW + MINUTE)

            async def process(connection: AsyncConnection, ticket_id: UUID, now: datetime):
                assert now == NOW
                assert connection.in_transaction()
                seen.append(ticket_id)
                return now + 2 * MINUTE if ticket_id == first else None

            assert await process_due_batch(
                engine, company_id=company_id, now=NOW, limit=2, process_ticket=process,
            ) == 2
            assert await process_due_batch(
                engine, company_id=company_id, now=NOW, limit=2, process_ticket=process,
            ) == 0
            assert seen == [first, second]
            async with company_transaction(engine, company_id) as connection:
                assert await read_next_check(connection, first) == NOW + 2 * MINUTE
                assert await read_next_check(connection, second) is None
                assert await read_next_check(connection, third) == NOW + MINUTE
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_due_batch_rolls_back_schedule_and_handler_writes_on_failure(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        try:
            async with company_transaction(engine, company_id) as connection:
                first = await insert_ticket_state(connection, company_id, NOW, NOW - MINUTE)
                second = await insert_ticket_state(connection, company_id, NOW, NOW)

            async def process(connection: AsyncConnection, ticket_id: UUID, now: datetime):
                if ticket_id == second:
                    assert await read_next_check(connection, first) == now + MINUTE
                    raise InterruptedError("second ticket failed")
                await connection.execute(
                    text("""
                        UPDATE analytics.ticket_state SET frt_breach_notified = TRUE
                        WHERE ticket_id = :ticket_id
                    """),
                    {"ticket_id": ticket_id},
                )
                return now + MINUTE

            with pytest.raises(InterruptedError, match="second ticket failed"):
                await process_due_batch(
                    engine, company_id=company_id, now=NOW, limit=2, process_ticket=process,
                )
            async with company_transaction(engine, company_id) as connection:
                assert await read_next_check(connection, first) == NOW - MINUTE
                assert await read_next_check(connection, second) == NOW
                assert not await connection.scalar(
                    text("""
                        SELECT frt_breach_notified FROM analytics.ticket_state
                        WHERE ticket_id = :ticket_id
                    """),
                    {"ticket_id": first},
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize("offset", [timedelta(), -MINUTE])
def test_process_due_batch_rejects_check_times_that_would_repeat_immediately(
    migrated_database_dsn: str, offset: timedelta,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, NOW, NOW - MINUTE)

            async def process(connection: AsyncConnection, ticket_id: UUID, now: datetime):
                return now + offset

            with pytest.raises(ValueError, match="next check must be after now"):
                await process_due_batch(
                    engine, company_id=company_id, now=NOW, limit=1, process_ticket=process,
                )
            async with company_transaction(engine, company_id) as connection:
                assert await read_next_check(connection, ticket_id) == NOW - MINUTE
        finally:
            await engine.dispose()

    asyncio.run(check())
