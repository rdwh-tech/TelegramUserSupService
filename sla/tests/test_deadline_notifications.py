import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import test_database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from test_deadline_processing import COMPANY, MINUTE, START, seed_ticket

import deadline_processing
from database import company_transaction, create_db_engine
from deadline_processing import process_ticket_deadline

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

THRESHOLD_TICKET = UUID(int=4201)
STALE_CHECK_TICKET = UUID(int=4202)
ROLLBACK_TICKET = UUID(int=4203)


async def pending_notifications(connection: AsyncConnection, ticket_id: UUID) -> list[dict]:
    bodies = await connection.scalars(text("""
        SELECT body FROM analytics.sla_outbox
        WHERE company_id = :company_id AND published_at IS NULL
          AND convert_from(body, 'UTF8')::jsonb -> 'payload' ->> 'ticket_id' = :ticket_id
        ORDER BY available_at, event_id
    """), {"company_id": COMPANY, "ticket_id": str(ticket_id)})
    return [json.loads(body) for body in bodies]


def test_scheduler_notifies_warning_and_breaches_without_duplicates(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, THRESHOLD_TICKET)
            for minutes in (0, 7, 8, 11, 12, 21, 22):
                async with company_transaction(engine, COMPANY) as connection:
                    await process_ticket_deadline(connection, THRESHOLD_TICKET, START + minutes * MINUTE, company_id=COMPANY)

            async with company_transaction(engine, COMPANY) as connection:
                events = await pending_notifications(connection, THRESHOLD_TICKET)

            updates = [event for event in events if event["event_type"] == "sla.metrics_updated"]
            breaches = [event for event in events if event["event_type"] == "sla.breached"]
            assert [event["payload"]["sla_status"] for event in updates] == ["ok", "warning", "breached", "breached"]
            assert [datetime.fromisoformat(event["occurred_at"]) for event in updates] == [
                START + minutes * MINUTE for minutes in (0, 7, 11, 21)
            ]
            assert [(event["payload"]["is_frt_breached"], event["payload"]["is_ttr_breached"]) for event in updates] == [
                (False, False), (False, False), (True, False), (True, True),
            ]
            assert [event["payload"]["metric"] for event in breaches] == ["frt", "ttr"]
            assert [event["correlation_id"] for event in breaches] == [event["correlation_id"] for event in updates[2:]]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_scheduler_does_not_notify_for_a_stale_calculation(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, STALE_CHECK_TICKET)
                await process_ticket_deadline(connection, STALE_CHECK_TICKET, START + 11 * MINUTE, company_id=COMPANY)
                initial = await pending_notifications(connection, STALE_CHECK_TICKET)
                assert {event["event_type"] for event in initial} == {"sla.metrics_updated", "sla.breached"}

                await process_ticket_deadline(connection, STALE_CHECK_TICKET, START + 7 * MINUTE, company_id=COMPANY)
                assert await pending_notifications(connection, STALE_CHECK_TICKET) == initial
                calculated_at = await connection.scalar(text("""
                    SELECT calculated_at FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": STALE_CHECK_TICKET})
                assert calculated_at == START + 11 * MINUTE
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_outbox_failure_rolls_back_scheduler_metrics_and_breach_markers(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        now = START + 11 * MINUTE
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await seed_ticket(connection, ROLLBACK_TICKET)

            with monkeypatch.context() as patch:
                patch.setattr(deadline_processing, "enqueue_sla_events", AsyncMock(side_effect=RuntimeError("outbox failed")))
                with pytest.raises(RuntimeError, match="outbox failed"):
                    async with company_transaction(engine, COMPANY) as connection:
                        await process_ticket_deadline(connection, ROLLBACK_TICKET, now, company_id=COMPANY)

            async with company_transaction(engine, COMPANY) as connection:
                assert await pending_notifications(connection, ROLLBACK_TICKET) == []
                assert await connection.scalar(text("""
                    SELECT 1 FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": ROLLBACK_TICKET}) is None
                assert await connection.scalar(text("""
                    SELECT frt_breach_notified FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ROLLBACK_TICKET}) is False

                await process_ticket_deadline(connection, ROLLBACK_TICKET, now, company_id=COMPANY)
                events = await pending_notifications(connection, ROLLBACK_TICKET)
                assert {event["event_type"] for event in events} == {"sla.metrics_updated", "sla.breached"}
        finally:
            await engine.dispose()

    asyncio.run(check())
