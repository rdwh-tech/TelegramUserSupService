import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import test_database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from test_event_dispatch import example
from test_metrics_persistence import STORED_METRICS

import event_dispatch
from database import company_transaction, create_db_engine
from event_consumer import EventToApply
from event_processing import process_event_once

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

COMPANY = UUID(int=1)
LIFECYCLE_TICKET = UUID(int=4001)
ESCALATED_TICKET = UUID(int=4002)
ROLLBACK_TICKET = UUID(int=4003)


def incoming(
    event_name: str,
    ticket_id: UUID,
    *,
    occurred_at: str | None = None,
    payload_fields: dict[str, object] | None = None,
) -> EventToApply:
    event = example(event_name)
    event.update(event_id=str(uuid4()), company_id=str(COMPANY))
    event["payload"].update(ticket_id=str(ticket_id), **(payload_fields or {}))
    if occurred_at is not None:
        event["occurred_at"] = occurred_at
    operation = event_dispatch.decode_sla_event(event)
    assert operation is not None
    return operation


async def apply(engine: AsyncEngine, event: EventToApply) -> bool:
    return await process_event_once(engine, event.event_id, event.company_id, event.apply)


async def metrics_for(engine: AsyncEngine, ticket_id: UUID):
    async with company_transaction(engine, COMPANY) as connection:
        result = await connection.execute(STORED_METRICS, {"ticket_id": ticket_id})
        return result.mappings().one()


def test_creation_first_reply_and_closure_persist_metrics_immediately(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            created = incoming("ticket_created", LIFECYCLE_TICKET)
            assert await apply(engine, created)
            initial = await metrics_for(engine, LIFECYCLE_TICKET)
            started_at = datetime.fromisoformat(example("ticket_created")["payload"]["created_at"])
            assert initial["frt_deadline"] == started_at + timedelta(minutes=15)
            assert initial["ttr_deadline"] == started_at + timedelta(minutes=120)
            assert initial["actual_frt_minutes"] is None

            response = incoming("message_created", LIFECYCLE_TICKET)
            assert await apply(engine, response)
            answered = await metrics_for(engine, LIFECYCLE_TICKET)
            assert answered["actual_frt_minutes"] == Decimal("17.30")
            assert answered["is_frt_breached"] is True
            assert answered["actual_ttr_minutes"] is None
            assert not await apply(engine, response)
            assert await metrics_for(engine, LIFECYCLE_TICKET) == answered

            closed_at = "2026-11-19T10:30:12Z"
            closed = incoming(
                "ticket_status_changed", LIFECYCLE_TICKET, occurred_at=closed_at,
                payload_fields={"new_status": "closed", "changed_at": closed_at},
            )
            assert await apply(engine, closed)
            final = await metrics_for(engine, LIFECYCLE_TICKET)
            assert final["actual_frt_minutes"] == Decimal("17.30")
            assert final["actual_ttr_minutes"] == Decimal("32.00")
            assert final["is_ttr_breached"] is False
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_escalation_updates_deadlines_but_stale_status_and_rating_leave_timers_unchanged(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            created = incoming("ticket_created", ESCALATED_TICKET)
            assert await apply(engine, created)
            escalated = incoming("ticket_escalated", ESCALATED_TICKET)
            assert await apply(engine, escalated)
            metrics = await metrics_for(engine, ESCALATED_TICKET)
            assert metrics["frt_deadline"] == datetime.fromisoformat("2026-11-19T10:45:00Z")
            assert metrics["ttr_deadline"] == datetime.fromisoformat("2026-11-19T10:58:12Z")

            recent = incoming("ticket_status_changed", ESCALATED_TICKET, occurred_at="2026-11-19T10:45:01Z")
            assert await apply(engine, recent)
            recent_metrics = await metrics_for(engine, ESCALATED_TICKET)
            stale = incoming("ticket_status_changed", ESCALATED_TICKET)
            assert await apply(engine, stale)
            rating = incoming("ticket_rated", ESCALATED_TICKET)
            assert await apply(engine, rating)
            assert await metrics_for(engine, ESCALATED_TICKET) == recent_metrics
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_metrics_failure_rolls_back_state_and_event_claim_for_retry(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            created = incoming("ticket_created", ROLLBACK_TICKET)
            failure = AsyncMock(side_effect=RuntimeError("metrics storage failed"))
            with monkeypatch.context() as patch:
                patch.setattr(event_dispatch, "recalculate_ticket_metrics", failure, raising=False)
                with pytest.raises(RuntimeError, match="metrics storage failed"):
                    await apply(engine, created)

            async with company_transaction(engine, COMPANY) as connection:
                assert await connection.scalar(text("""
                    SELECT 1 FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ROLLBACK_TICKET}) is None
                assert await connection.scalar(text("""
                    SELECT 1 FROM analytics.processed_events WHERE event_id = :event_id
                """), {"event_id": created.event_id}) is None

            assert await apply(engine, created)
            assert (await metrics_for(engine, ROLLBACK_TICKET))["frt_deadline"] is not None
        finally:
            await engine.dispose()

    asyncio.run(check())
