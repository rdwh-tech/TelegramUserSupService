import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import test_database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from test_event_dispatch import example
from test_event_metrics import COMPANY, apply, incoming, metrics_for

import event_dispatch
from database import company_transaction, create_db_engine

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

CHANGE_TICKET = UUID(int=4101)
UNCHANGED_TICKET = UUID(int=4102)
ROLLBACK_TICKET = UUID(int=4103)


async def pending_updates(engine: AsyncEngine, ticket_id: UUID) -> list[dict]:
    async with company_transaction(engine, COMPANY) as connection:
        bodies = await connection.scalars(text("""
            SELECT body FROM analytics.sla_outbox
            WHERE company_id = :company_id AND event_type = 'sla.metrics_updated' AND published_at IS NULL
              AND convert_from(body, 'UTF8')::jsonb -> 'payload' ->> 'ticket_id' = :ticket_id
            ORDER BY available_at
        """), {"company_id": COMPANY, "ticket_id": str(ticket_id)})
        return [json.loads(body) for body in bodies]


def test_creation_reply_and_closure_queue_updates_with_persisted_metrics(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            created = incoming("ticket_created", CHANGE_TICKET)
            reply = incoming("message_created", CHANGE_TICKET)
            closed_at = "2026-11-19T10:30:12Z"
            closed = incoming(
                "ticket_status_changed", CHANGE_TICKET, occurred_at=closed_at,
                payload_fields={"new_status": "closed", "changed_at": closed_at},
            )
            for event in (created, reply, closed):
                assert await apply(engine, event)
            assert not await apply(engine, reply)

            updates = await pending_updates(engine, CHANGE_TICKET)
            assert len(updates) == 3
            assert len({update["event_id"] for update in updates}) == 3
            assert [update["correlation_id"] for update in updates] == [
                example(name)["correlation_id"] for name in ("ticket_created", "message_created", "ticket_status_changed")
            ]
            assert updates[0]["payload"]["actual_frt_minutes"] is None
            assert updates[1]["payload"]["actual_frt_minutes"] == 17.30
            assert updates[1]["payload"]["actual_ttr_minutes"] is None
            assert updates[2]["payload"]["actual_ttr_minutes"] == 32
            assert updates[2]["payload"]["is_ttr_breached"] is False
            metrics = await metrics_for(engine, CHANGE_TICKET)
            assert datetime.fromisoformat(updates[2]["payload"]["calculated_at"]) == metrics["calculated_at"]
            assert updates[2]["payload"]["sla_status"] == metrics["sla_status"]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_assignment_with_unchanged_metrics_does_not_add_an_update(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            assert await apply(engine, incoming("ticket_created", UNCHANGED_TICKET))
            initial = await pending_updates(engine, UNCHANGED_TICKET)
            assert len(initial) == 1

            assert await apply(engine, incoming("ticket_assigned", UNCHANGED_TICKET))
            assert await pending_updates(engine, UNCHANGED_TICKET) == initial
            async with company_transaction(engine, COMPANY) as connection:
                assigned = await connection.scalar(text("""
                    SELECT assigned_operator_id FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": UNCHANGED_TICKET})
            assert str(assigned) == example("ticket_assigned")["payload"]["operator_id"]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_outbox_failure_rolls_back_metrics_and_allows_same_event_to_retry(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            created = incoming("ticket_created", ROLLBACK_TICKET)
            with monkeypatch.context() as patch:
                patch.setattr(
                    event_dispatch, "enqueue_sla_events",
                    AsyncMock(side_effect=RuntimeError("outbox insert failed")), raising=False,
                )
                with pytest.raises(RuntimeError, match="outbox insert failed"):
                    await apply(engine, created)

            async with company_transaction(engine, COMPANY) as connection:
                assert await connection.scalar(text("""
                    SELECT 1 FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": ROLLBACK_TICKET}) is None
                assert await connection.scalar(text("""
                    SELECT 1 FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ROLLBACK_TICKET}) is None

            assert await pending_updates(engine, ROLLBACK_TICKET) == []
            assert await apply(engine, created)
            assert len(await pending_updates(engine, ROLLBACK_TICKET)) == 1
        finally:
            await engine.dispose()

    asyncio.run(check())
