import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import test_reconciliation
from sqlalchemy import text

from database import company_transaction, create_db_engine
from reconciliation import ReconciliationCandidate, reconcile_company
from test_database import insert_ticket_state
from ticket_recovery import restore_missing_ticket_state

database_dsn = test_reconciliation.database_dsn
reconciliation_dsn = test_reconciliation.reconciliation_dsn

COMPANY = UUID(int=600)
OTHER_COMPANY = UUID(int=700)
OPEN_TICKET = UUID(int=601)
CLOSED_TICKET = UUID(int=602)
CYCLE_START = datetime(2026, 12, 8, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def test_restores_missing_ticket_from_its_current_escalated_cycle(reconciliation_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        now = CYCLE_START + 6 * MINUTE
        handler = partial(restore_missing_ticket_state, company_id=COMPANY, calculated_at=now)
        try:
            assert await reconcile_company(
                engine, company_id=COMPANY, through=now, page_size=1, restore_ticket=handler,
            ) == 1
            async with company_transaction(engine, COMPANY) as connection:
                row = await connection.execute(text("""
                    SELECT status, escalation_level, cycle_started_at, escalated_at,
                           assigned_operator_id, first_response_at, last_status_event_at,
                           schedule->>'timezone', frt_deadline, ttr_deadline, next_check_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": OPEN_TICKET})
                assert row.one() == (
                    "in_progress", "l2", CYCLE_START, CYCLE_START + 5 * MINUTE,
                    UUID(int=611), None, CYCLE_START + 5 * MINUTE,
                    "UTC", CYCLE_START + 10 * MINUTE, CYCLE_START + 30 * MINUTE,
                    CYCLE_START + timedelta(minutes=8, seconds=30),
                )
                assert await connection.scalar(text("""
                    SELECT sla_status FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": OPEN_TICKET}) == "ok"

            assert await reconcile_company(
                engine, company_id=COMPANY, through=now, page_size=1, restore_ticket=handler,
            ) == 0
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_restores_closed_ticket_with_current_schedule_when_snapshot_is_empty(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        now = CYCLE_START + 40 * MINUTE
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await restore_missing_ticket_state(
                    connection, ReconciliationCandidate(CLOSED_TICKET, now),
                    company_id=COMPANY, calculated_at=now,
                )
                row = await connection.execute(text("""
                    SELECT status, first_response_at, closed_at, schedule->>'timezone', next_check_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": CLOSED_TICKET})
                assert row.one() == (
                    "closed", CYCLE_START + 4 * MINUTE, CYCLE_START + 39 * MINUTE, "Europe/Moscow", None,
                )
                row = await connection.execute(text("""
                    SELECT actual_frt_minutes, actual_ttr_minutes, sla_status
                    FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
                """), {"ticket_id": CLOSED_TICKET})
                assert row.one() == (4, 39, "ok")
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_recovery_preserves_event_state_and_ignores_a_ticket_outside_the_company(
    reconciliation_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        ticket = UUID(int=701)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await restore_missing_ticket_state(
                    connection, ReconciliationCandidate(ticket, CYCLE_START),
                    company_id=COMPANY, calculated_at=CYCLE_START,
                )
                assert not await connection.scalar(text("""
                    SELECT EXISTS(SELECT 1 FROM analytics.ticket_state WHERE ticket_id = :ticket_id)
                """), {"ticket_id": ticket})

            async with company_transaction(engine, OTHER_COMPANY) as connection:
                await insert_ticket_state(connection, OTHER_COMPANY, CYCLE_START - MINUTE, ticket_id=ticket)
                await restore_missing_ticket_state(
                    connection, ReconciliationCandidate(ticket, CYCLE_START),
                    company_id=OTHER_COMPANY, calculated_at=CYCLE_START,
                )
                row = await connection.execute(text("""
                    SELECT cycle_started_at, status
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket})
                assert row.one() == (CYCLE_START - MINUTE, "new")
        finally:
            await engine.dispose()

    asyncio.run(check())
