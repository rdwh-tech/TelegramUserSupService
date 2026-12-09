import asyncio
import json
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import test_database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from database import company_transaction, create_db_engine
from deadline_processing import process_ticket_deadline
from deadline_scheduler import process_due_batch

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

COMPANY = UUID(int=1)
START = datetime(2026, 12, 3, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
BREACH_TICK = datetime.resolution


async def seed_ticket(
    connection: AsyncConnection,
    ticket_id: UUID,
    *,
    first_response_at: datetime | None = None,
    has_working_shift: bool = True,
    scheduled: bool = False,
    started_at: datetime = START,
) -> None:
    await connection.execute(text("""
        INSERT INTO analytics.ticket_state (
            ticket_id, company_id, status, escalation_level, cycle_started_at,
            first_response_at, policy, schedule, last_status_event_at, next_check_at
        ) VALUES (
            :ticket_id, :company_id, 'new', 'l1', :started_at, :first_response_at,
            CAST(:policy AS jsonb),
            CAST(:schedule AS jsonb), :started_at, :next_check_at
        )
    """), {
        "ticket_id": ticket_id, "company_id": COMPANY, "started_at": started_at,
        "first_response_at": first_response_at, "next_check_at": started_at if scheduled else None,
        "policy": json.dumps({"l1": {"frt_limit_minutes": 10, "ttr_limit_minutes": 20}}),
        "schedule": json.dumps({"timezone": "UTC", "days": [
            {"day_of_week": 4, "is_working_day": has_working_shift,
             "start_time": "09:00", "end_time": "17:00"},
        ]}),
    })


async def recorded_breaches(connection: AsyncConnection, ticket_id: UUID) -> list[dict]:
    bodies = await connection.scalars(text("""
        SELECT body FROM analytics.sla_outbox
        WHERE company_id = :company_id AND event_type = 'sla.breached'
    """), {"company_id": COMPANY})
    events = [json.loads(body)["payload"] for body in bodies]
    return [event for event in events if event["ticket_id"] == str(ticket_id)]


def test_scheduler_persists_metrics_and_queues_each_breach_once(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        ticket = UUID("10000000-0000-0000-0000-000000000007")
        handle_ticket = partial(process_ticket_deadline, company_id=COMPANY)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, ticket, scheduled=True)

            warning_at = START + 7 * MINUTE
            assert await process_due_batch(
                engine, company_id=COMPANY, now=warning_at, limit=1, process_ticket=handle_ticket,
            ) == 1
            async with company_transaction(engine, COMPANY) as connection:
                assert await connection.scalar(text("""
                    SELECT sla_status FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket}) == "warning"
                assert await recorded_breaches(connection, ticket) == []
                assert await connection.scalar(text("""
                    SELECT next_check_at FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket}) == START + 10 * MINUTE + BREACH_TICK

            for minutes in (11, 14, 21):
                assert await process_due_batch(
                    engine, company_id=COMPANY, now=START + minutes * MINUTE,
                    limit=1, process_ticket=handle_ticket,
                ) == 1

            async with company_transaction(engine, COMPANY) as connection:
                row = await connection.execute(text("""
                    SELECT frt_breach_notified, ttr_breach_notified, next_check_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket})
                assert row.one() == (True, True, None)
                assert sorted(e["metric"] for e in await recorded_breaches(connection, ticket)) == [
                    "frt", "ttr",
                ]
                row = await connection.execute(text("""
                    SELECT sla_status, is_frt_breached, is_ttr_breached
                    FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket})
                assert row.one() == ("breached", True, True)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_scheduler_skips_completed_frt_when_scheduling_next_check(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        ticket = UUID("10000000-0000-0000-0000-000000000008")
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, ticket, first_response_at=START + MINUTE)
                assert await process_ticket_deadline(
                    connection, ticket, START + 7 * MINUTE, company_id=COMPANY,
                ) == START + 14 * MINUTE
                assert await recorded_breaches(connection, ticket) == []
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_scheduler_clears_check_without_writing_null_deadlines(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        ticket = UUID("10000000-0000-0000-0000-000000000009")
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, ticket, has_working_shift=False)
                assert await process_ticket_deadline(connection, ticket, START, company_id=COMPANY) is None
                assert not await connection.scalar(text("""
                    SELECT EXISTS(SELECT 1 FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id)
                """), {"ticket_id": ticket})
                assert await recorded_breaches(connection, ticket) == []
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_scheduler_checks_at_the_next_shift_before_future_thresholds(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        ticket = UUID("10000000-0000-0000-0000-000000000010")
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, ticket, started_at=START - 2 * MINUTE)
                assert await process_ticket_deadline(
                    connection, ticket, START - MINUTE, company_id=COMPANY,
                ) == START
                assert await process_ticket_deadline(
                    connection, ticket, START, company_id=COMPANY,
                ) == START + 7 * MINUTE
        finally:
            await engine.dispose()

    asyncio.run(check())
