import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import pytest
import test_reconciliation
from sqlalchemy import text

from database import company_transaction, create_db_engine
from reconciliation import ReconciliationCandidate, reconcile_company
from test_database import insert_ticket_state
from ticket_recovery import reconcile_ticket_state, restore_missing_ticket_state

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


@pytest.mark.parametrize("old_cycle", [False, True])
def test_reconciliation_repairs_missed_escalation_or_reopen(
    reconciliation_dsn: str, old_cycle: bool,
) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        now = CYCLE_START + 6 * MINUTE
        candidate = ReconciliationCandidate(OPEN_TICKET, CYCLE_START + 5 * MINUTE)
        identifiers = {"ticket_id": OPEN_TICKET}
        try:
            async with company_transaction(engine, COMPANY) as connection:
                async with connection.begin_nested() as savepoint:
                    await restore_missing_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=now,
                    )
                    await connection.execute(text("""
                        UPDATE analytics.ticket_state
                        SET status = :status, escalation_level = 'l1', assigned_operator_id = NULL,
                            cycle_started_at = :started_at, escalated_at = NULL,
                            first_response_at = :started_at, closed_at = :closed_at,
                            last_status_event_at = :started_at,
                            frt_breach_notified = TRUE, ttr_breach_notified = TRUE,
                            schedule = CAST(:schedule AS jsonb)
                        WHERE ticket_id = :ticket_id
                    """), {
                        **identifiers,
                        "status": "closed" if old_cycle else "new",
                        "started_at": CYCLE_START - timedelta(days=1) if old_cycle else CYCLE_START,
                        "closed_at": CYCLE_START - MINUTE if old_cycle else None,
                        "schedule": '{"timezone":"Europe/Moscow","days":[{"day_of_week":2,'
                                    '"is_working_day":true,"start_time":"12:00","end_time":"18:00"}]}',
                    })

                    await reconcile_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=now,
                    )
                    row = await connection.execute(text("""
                        SELECT status, escalation_level, assigned_operator_id, cycle_started_at,
                               escalated_at, first_response_at, closed_at, schedule->>'timezone',
                               frt_breach_notified, ttr_breach_notified
                        FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                    """), identifiers)
                    assert row.one() == (
                        "in_progress", "l2", UUID(int=611), CYCLE_START,
                        CYCLE_START + 5 * MINUTE, None, None,
                        "UTC" if old_cycle else "Europe/Moscow", not old_cycle, not old_cycle,
                    )
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_reconciliation_recovers_closure_and_recalculates_metrics(reconciliation_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        now = CYCLE_START + 40 * MINUTE
        candidate = ReconciliationCandidate(CLOSED_TICKET, now - MINUTE)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                async with connection.begin_nested() as savepoint:
                    await restore_missing_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=now,
                    )
                    await connection.execute(text("""
                        UPDATE analytics.ticket_state
                        SET status = 'in_progress', closed_at = NULL,
                            next_check_at = :now, last_status_event_at = :cycle_start
                        WHERE ticket_id = :ticket_id
                    """), {"ticket_id": CLOSED_TICKET, "now": now, "cycle_start": CYCLE_START})
                    await connection.execute(text("""
                        UPDATE public.ticket_sla_metrics SET actual_ttr_minutes = NULL
                        WHERE ticket_id = :ticket_id
                    """), {"ticket_id": CLOSED_TICKET})

                    await reconcile_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=now,
                    )
                    row = await connection.execute(text("""
                        SELECT state.status, state.closed_at, state.next_check_at, metrics.actual_ttr_minutes
                        FROM analytics.ticket_state AS state
                        JOIN public.ticket_sla_metrics AS metrics USING (ticket_id)
                        WHERE state.ticket_id = :ticket_id
                    """), {"ticket_id": CLOSED_TICKET})
                    assert row.one() == ("closed", now - MINUTE, None, 39)
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_reconciliation_preserves_newer_events_and_their_first_response(reconciliation_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(reconciliation_dsn)
        now = CYCLE_START + 12 * MINUTE
        candidate = ReconciliationCandidate(OPEN_TICKET, CYCLE_START + 5 * MINUTE)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                async with connection.begin_nested() as savepoint:
                    await restore_missing_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=now,
                    )
                    later_event = CYCLE_START + 8 * MINUTE
                    await connection.execute(text("""
                        UPDATE analytics.ticket_state
                        SET status = 'waiting_client', last_status_event_at = :event_at,
                            first_response_at = :event_at
                        WHERE ticket_id = :ticket_id
                    """), {"ticket_id": OPEN_TICKET, "event_at": later_event})

                    await reconcile_ticket_state(
                        connection, candidate, company_id=COMPANY, calculated_at=now,
                    )
                    row = await connection.execute(text("""
                        SELECT status, last_status_event_at, first_response_at
                        FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                    """), {"ticket_id": OPEN_TICKET})
                    assert row.one() == ("waiting_client", later_event, later_event)
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())
