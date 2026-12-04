import asyncio
import json
import os
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from database import company_transaction, create_db_engine
from metrics_persistence import recalculate_ticket_metrics, store_ticket_metrics
from sla_math import SLAResult, SLAStatus, calculate_sla
from working_hours import WorkingSchedule


COMPANY = UUID(int=1)
OTHER_COMPANY = UUID(int=2)
TICKET = UUID("10000000-0000-0000-0000-000000000001")
TICKET_FOR_SCOPE_TEST = UUID("10000000-0000-0000-0000-000000000002")
TICKET_FOR_ROLLBACK = UUID("10000000-0000-0000-0000-000000000003")
STARTED_AT = datetime(2026, 12, 3, 9, tzinfo=UTC)
SCHEDULE = WorkingSchedule("UTC", {4: (time(9), time(17))})
STORED_METRICS = text("""
    SELECT frt_deadline, ttr_deadline, actual_frt_minutes, actual_ttr_minutes,
           is_frt_breached, is_ttr_breached, is_sla_violated, sla_status, calculated_at
    FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id
""")


@pytest.fixture
def metrics_database_dsn() -> str:
    dsn = os.environ.get("SLA_TEST_DB_DSN")
    if not dsn:
        pytest.skip("SLA_TEST_DB_DSN must point to a PostgreSQL test login")
    return dsn


def metrics_at(now: datetime, *, closed_at: datetime | None = None) -> SLAResult:
    response_time = STARTED_AT + timedelta(minutes=7, seconds=30)
    if closed_at is not None:
        response_time = STARTED_AT + timedelta(minutes=11)
    return calculate_sla(
        SCHEDULE, now=now,
        frt_started_at=STARTED_AT, ttr_started_at=STARTED_AT,
        frt_limit_minutes=10, ttr_limit_minutes=60,
        first_response_at=response_time, closed_at=closed_at,
    )


def test_stores_and_updates_one_metrics_row_without_overwriting_it_with_an_older_result(
    metrics_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(metrics_database_dsn)
        first_check = STARTED_AT + timedelta(minutes=50)
        closed_at = STARTED_AT + timedelta(minutes=75)
        identifiers = {"company_id": COMPANY, "ticket_id": TICKET}
        try:
            async with company_transaction(engine, COMPANY) as connection:
                first = metrics_at(first_check)
                assert await store_ticket_metrics(
                    connection, **identifiers, result=first, calculated_at=first_check
                )
                row = await connection.execute(STORED_METRICS, {"ticket_id": TICKET})
                assert row.one() == (
                    STARTED_AT + timedelta(minutes=10), STARTED_AT + timedelta(minutes=60),
                    Decimal("7.50"), None, False, False, False, "warning", first_check,
                )

            async with company_transaction(engine, COMPANY) as connection:
                assert await store_ticket_metrics(
                    connection, **identifiers,
                    result=metrics_at(closed_at, closed_at=closed_at), calculated_at=closed_at,
                )
                assert not await store_ticket_metrics(
                    connection, **identifiers, result=first, calculated_at=first_check
                )

            async with company_transaction(engine, COMPANY) as connection:
                row = await connection.execute(STORED_METRICS, {"ticket_id": TICKET})
                assert row.one() == (
                    STARTED_AT + timedelta(minutes=10), STARTED_AT + timedelta(minutes=60),
                    Decimal("11.00"), Decimal("75.00"), True, True, True, "breached", closed_at,
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_cannot_write_metrics_for_missing_or_foreign_tickets(metrics_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(metrics_database_dsn)
        now = STARTED_AT + timedelta(minutes=20)
        result = metrics_at(now)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert not await store_ticket_metrics(
                    connection, company_id=COMPANY, ticket_id=uuid4(), result=result, calculated_at=now
                )
                assert not await store_ticket_metrics(
                    connection, company_id=OTHER_COMPANY, ticket_id=TICKET_FOR_SCOPE_TEST,
                    result=result, calculated_at=now,
                )
                assert await store_ticket_metrics(
                    connection, company_id=COMPANY, ticket_id=TICKET_FOR_SCOPE_TEST,
                    result=result, calculated_at=now,
                )

            async with company_transaction(engine, OTHER_COMPANY) as connection:
                for company_id in (OTHER_COMPANY, COMPANY):
                    assert not await store_ticket_metrics(
                        connection, company_id=company_id, ticket_id=TICKET_FOR_SCOPE_TEST,
                        result=result, calculated_at=now,
                    )
                row = await connection.execute(STORED_METRICS, {"ticket_id": TICKET_FOR_SCOPE_TEST})
                assert row.one_or_none() is None
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_metrics_write_rolls_back_with_the_callers_transaction(metrics_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(metrics_database_dsn)
        now = STARTED_AT + timedelta(minutes=20)
        try:
            with pytest.raises(ValueError, match="abort transaction"):
                async with company_transaction(engine, COMPANY) as connection:
                    assert await store_ticket_metrics(
                        connection, company_id=COMPANY, ticket_id=TICKET_FOR_ROLLBACK,
                        result=metrics_at(now), calculated_at=now,
                    )
                    raise ValueError("abort transaction")

            async with company_transaction(engine, COMPANY) as connection:
                row = await connection.execute(STORED_METRICS, {"ticket_id": TICKET_FOR_ROLLBACK})
                assert row.one_or_none() is None
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.fixture
def metrics_state_dsn(metrics_database_dsn: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SLA_DB_DSN", metrics_database_dsn)
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    return metrics_database_dsn


@pytest.mark.parametrize(
    ("ticket_number", "escalated", "closed", "expected_status", "frt_deadline", "ttr_deadline"),
    [
        (4, False, False, SLAStatus.WARNING, 10, 60),
        (5, False, True, SLAStatus.BREACHED, 10, 60),
        (6, True, False, SLAStatus.BREACHED, 15, 20),
    ],
)
def test_recalculates_metrics_using_persisted_schedule_policy_and_cycle(
    metrics_state_dsn: str, ticket_number: int, escalated: bool, closed: bool,
    expected_status: SLAStatus, frt_deadline: int, ttr_deadline: int,
) -> None:
    async def check() -> None:
        engine = create_db_engine(metrics_state_dsn)
        ticket = UUID(f"10000000-0000-0000-0000-{ticket_number:012d}")
        now = STARTED_AT + timedelta(minutes=75 if closed else 50)
        escalation_time = STARTED_AT + timedelta(minutes=10) if escalated else None
        response_minutes = 13 if escalated else (11 if closed else 7)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                await connection.execute(text("""
                    INSERT INTO analytics.ticket_state (
                        ticket_id, company_id, status, escalation_level, cycle_started_at,
                        escalated_at, first_response_at, closed_at, policy, schedule, last_status_event_at
                    ) VALUES (
                        :ticket_id, :company_id, :status, :level, :started_at, :escalated_at,
                        :first_response_at, :closed_at, CAST(:policy AS jsonb), CAST(:schedule AS jsonb),
                        :started_at
                    )
                """), {
                    "ticket_id": ticket, "company_id": COMPANY, "status": "closed" if closed else "new",
                    "level": "l2" if escalated else "l1", "started_at": STARTED_AT,
                    "escalated_at": escalation_time, "closed_at": now if closed else None,
                    "first_response_at": STARTED_AT + timedelta(minutes=response_minutes),
                    "policy": json.dumps({
                        "l1": {"frt_limit_minutes": 10, "ttr_limit_minutes": 60},
                        "l2": {"frt_limit_minutes": 5, "ttr_limit_minutes": 20},
                    }),
                    "schedule": json.dumps({
                        "timezone": "UTC", "days": [
                            {"day_of_week": 4, "is_working_day": True,
                             "start_time": "09:00", "end_time": "17:00"},
                        ],
                    }),
                })
                result = await recalculate_ticket_metrics(
                    connection, company_id=COMPANY, ticket_id=ticket, calculated_at=now
                )
                assert result is not None
                assert result.status == expected_status

            async with company_transaction(engine, COMPANY) as connection:
                row = await connection.execute(STORED_METRICS, {"ticket_id": ticket})
                assert row.one() == (
                    STARTED_AT + timedelta(minutes=frt_deadline),
                    STARTED_AT + timedelta(minutes=ttr_deadline),
                    Decimal(response_minutes - (10 if escalated else 0)),
                    Decimal(75) if closed else None,
                    closed, escalated or closed, escalated or closed, expected_status.value, now,
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_missing_ticket_state_does_not_create_metrics(metrics_state_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(metrics_state_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                assert await recalculate_ticket_metrics(
                    connection, company_id=COMPANY, ticket_id=uuid4(), calculated_at=STARTED_AT
                ) is None
        finally:
            await engine.dispose()

    asyncio.run(check())
