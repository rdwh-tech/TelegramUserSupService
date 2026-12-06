import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from database import analytics_transaction, company_transaction, create_db_engine
from event_consumer import EventEnvelope, consume_deliveries, consume_events, decode_event
from event_processing import process_delivery, process_event_once
from main import Settings, create_app
from ticket_events import TicketStateNotReady, apply_ticket_event, decode_ticket_event
from ticket_state import (
    EscalationLevel,
    StatusChangeResult,
    TicketAssignment,
    TicketCreation,
    TicketEscalation,
    TicketStatus,
    TicketStatusChange,
    apply_status_change,
    apply_ticket_assignment,
    apply_ticket_creation,
    apply_ticket_escalation,
)


ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"
CONTRACT_EXAMPLES = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"


@pytest.fixture
def database_dsn() -> str:
    dsn = os.environ.get("SLA_TEST_DB_DSN")
    if not dsn:
        pytest.skip("SLA_TEST_DB_DSN must point to a PostgreSQL test login")
    return dsn


def test_database_role_is_local_to_transaction(database_dsn: str) -> None:
    async def check_role() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with analytics_transaction(engine) as connection:
                result = await connection.execute(
                    text("SELECT current_user, session_user, pg_backend_pid()")
                )
                role, login, backend_pid = result.one()
                assert role == "analytics_svc"
                assert role != login

            async with engine.connect() as connection:
                result = await connection.execute(
                    text("SELECT current_user, pg_backend_pid()")
                )
                assert result.one() == (login, backend_pid)
        finally:
            await engine.dispose()

    asyncio.run(check_role())


def test_readiness_can_query_database_using_analytics_role(
    database_dsn: str, broker_url: str
) -> None:
    settings = Settings(db_dsn=SecretStr(database_dsn), amqp_url=SecretStr(broker_url))

    with TestClient(create_app(settings)) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_database_login_failure_does_not_fail_health(database_dsn: str, broker_url: str) -> None:
    invalid_url = make_url(database_dsn).set(password="invalid-sla-test-password")
    settings = Settings(
        db_dsn=SecretStr(invalid_url.render_as_string(hide_password=False)),
        amqp_url=SecretStr(broker_url),
    )

    with TestClient(create_app(settings)) as client:
        readiness = client.get("/ready")
        health = client.get("/health")

    assert readiness.status_code == 503
    assert readiness.json() == {"status": "not_ready"}
    assert health.status_code == 200


def test_readiness_requires_broker_settings(database_dsn: str) -> None:
    settings = Settings(db_dsn=SecretStr(database_dsn), amqp_url=None)

    with TestClient(create_app(settings)) as client:
        readiness = client.get("/ready")
        health = client.get("/health")

    assert readiness.status_code == 503
    assert health.status_code == 200


def test_closed_broker_channel_does_not_fail_health(database_dsn: str, broker_url: str) -> None:
    settings = Settings(db_dsn=SecretStr(database_dsn), amqp_url=SecretStr(broker_url))

    with TestClient(create_app(settings)) as client:
        assert client.get("/ready").status_code == 200
        channel = client.app_state["broker_channel"]
        client.portal.call(channel.close)

        assert client.get("/ready").status_code == 503
        assert client.get("/health").status_code == 200


def test_company_context_is_isolated_on_reused_connection(database_dsn: str) -> None:
    first_company = UUID("00000000-0000-0000-0000-000000000001")
    second_company = UUID("00000000-0000-0000-0000-000000000002")
    select_companies = text("SELECT company_id FROM sla_test.schedules")
    select_backend_pid = text("SELECT pg_backend_pid()")

    async def check_isolation() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, first_company) as connection:
                original_pid = await connection.scalar(select_backend_pid)
                assert (await connection.scalars(select_companies)).all() == [first_company]

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(select_backend_pid) == original_pid
                assert (await connection.scalars(select_companies)).all() == []

            with pytest.raises(RuntimeError, match="cancel this transaction"):
                async with company_transaction(engine, second_company) as connection:
                    assert await connection.scalar(select_backend_pid) == original_pid
                    assert (await connection.scalars(select_companies)).all() == [second_company]
                    raise RuntimeError("cancel this transaction")

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(select_backend_pid) == original_pid
                assert (await connection.scalars(select_companies)).all() == []
        finally:
            await engine.dispose()

    asyncio.run(check_isolation())


def test_company_context_rejects_an_empty_company_id(database_dsn: str) -> None:
    async def check_validation() -> None:
        engine = create_db_engine(database_dsn)
        try:
            with pytest.raises(ValueError, match="company_id"):
                async with company_transaction(engine, UUID(int=0)):
                    pytest.fail("an empty company ID must be rejected before querying")
        finally:
            await engine.dispose()

    asyncio.run(check_validation())


@pytest.fixture
def migrated_database_dsn(database_dsn: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SLA_DB_DSN", database_dsn)
    config = Config(str(ALEMBIC_CONFIG))
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    return database_dsn


def test_processed_events_migration_is_tracked(migrated_database_dsn: str) -> None:
    expected_version = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_current_head()

    async def check_schema() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with analytics_transaction(engine) as connection:
                version = await connection.scalar(
                    text("SELECT version_num FROM analytics.alembic_version")
                )
                assert version == expected_version
                columns = await connection.execute(
                    text(
                        "SELECT column_name, data_type, is_nullable "
                        "FROM information_schema.columns "
                        "WHERE table_schema = 'analytics' AND table_name = 'processed_events' "
                        "ORDER BY ordinal_position"
                    )
                )
                assert columns.all() == [
                    ("event_id", "uuid", "NO"),
                    ("processed_at", "timestamp with time zone", "NO"),
                ]
        finally:
            await engine.dispose()

    asyncio.run(check_schema())


def test_processed_event_ids_cannot_be_inserted_twice(migrated_database_dsn: str) -> None:
    async def check_unique_event() -> None:
        engine = create_db_engine(migrated_database_dsn)
        event_id = uuid4()
        insert_event = text(
            "INSERT INTO analytics.processed_events (event_id) VALUES (:event_id) "
            "RETURNING processed_at"
        )
        try:
            async with analytics_transaction(engine) as connection:
                processed_at = await connection.scalar(insert_event, {"event_id": event_id})
                assert processed_at.utcoffset() is not None

            with pytest.raises(IntegrityError) as error:
                async with analytics_transaction(engine) as connection:
                    await connection.execute(insert_event, {"event_id": event_id})
            assert error.value.orig.sqlstate == "23505"
        finally:
            await engine.dispose()

    asyncio.run(check_unique_event())


async def insert_ticket_state(
    connection: AsyncConnection,
    company_id: UUID,
    started_at: datetime,
    next_check_at: datetime | None = None,
    *,
    ticket_id: UUID | None = None,
) -> UUID:
    ticket_id = ticket_id if ticket_id is not None else uuid4()
    await connection.execute(
        text("""
            INSERT INTO analytics.ticket_state (
                ticket_id, company_id, status, escalation_level, cycle_started_at,
                policy, schedule, last_status_event_at, next_check_at
            ) VALUES (
                :ticket_id, :company_id, 'new', 'l1', :started_at,
                '{"frt_limit_minutes": 15}', '{"timezone": "Europe/Moscow"}',
                :started_at, :next_check_at
            )
        """),
        {
            "ticket_id": ticket_id,
            "company_id": company_id,
            "started_at": started_at,
            "next_check_at": next_check_at,
        },
    )
    return ticket_id


@pytest.fixture
def ticket_creation() -> TicketCreation:
    created_at = datetime(2026, 12, 7, 9, tzinfo=UTC)
    return TicketCreation(
        company_id=uuid4(),
        ticket_id=uuid4(),
        status=TicketStatus.NEW,
        escalation_level=EscalationLevel.L1,
        created_at=created_at,
        occurred_at=created_at + timedelta(seconds=2),
        policy={
            "policy_id": str(uuid4()),
            "version": 1,
            "l1": {"frt_limit_minutes": 20, "ttr_limit_minutes": 60, "art_limit_minutes": 10},
            "l2": {"frt_limit_minutes": 50, "ttr_limit_minutes": 90, "art_limit_minutes": 30},
        },
        schedule={
            "timezone": "Europe/Moscow",
            "days": [
                {
                    "day_of_week": day,
                    "is_working_day": day == 1,
                    "start_time": "12:00" if day == 1 else None,
                    "end_time": "18:00" if day == 1 else None,
                }
                for day in range(1, 8)
            ],
        },
    )


@pytest.mark.parametrize(
    ("level", "in_working_hours", "first_response", "resolution", "first_check"),
    [
        (EscalationLevel.L1, True, 20, 60, 14),
        (EscalationLevel.L2, True, 50, 90, 35),
        (EscalationLevel.L1, False, 20, 60, 0),
    ],
)
def test_ticket_creation_stores_snapshots_and_initial_deadlines(
    migrated_database_dsn: str,
    ticket_creation: TicketCreation,
    level: EscalationLevel,
    in_working_hours: bool,
    first_response: int,
    resolution: int,
    first_check: int,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        work_starts = ticket_creation.created_at
        created_at = work_starts if in_working_hours else work_starts - timedelta(hours=5)
        creation = replace(
            ticket_creation,
            escalation_level=level,
            created_at=created_at,
            occurred_at=created_at + timedelta(seconds=2),
        )
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                assert await apply_ticket_creation(connection, creation)

            async with company_transaction(engine, creation.company_id) as connection:
                result = await connection.execute(text("""
                    SELECT company_id, status, escalation_level, cycle_started_at,
                           last_status_event_at, policy, schedule, frt_deadline,
                           ttr_deadline, next_check_at, first_response_at, closed_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == (
                    creation.company_id, "new", level.value, created_at, creation.occurred_at,
                    creation.policy, creation.schedule,
                    work_starts + timedelta(minutes=first_response),
                    work_starts + timedelta(minutes=resolution),
                    work_starts + timedelta(minutes=first_check), None, None,
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_ticket_creation_leaves_deadlines_unset_for_a_schedule_without_shifts(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = replace(
            ticket_creation,
            schedule={
                "timezone": "Europe/Moscow",
                "days": [
                    {"day_of_week": day, "is_working_day": False, "start_time": None, "end_time": None}
                    for day in range(1, 8)
                ],
            },
        )
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                assert await apply_ticket_creation(connection, creation)
                result = await connection.execute(text("""
                    SELECT frt_deadline, ttr_deadline, next_check_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == (None, None, None)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_repeated_ticket_creation_preserves_the_existing_state(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = ticket_creation
        closed_at = creation.created_at + timedelta(minutes=20)
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                assert await apply_ticket_creation(connection, creation)
                change = TicketStatusChange(
                    creation.company_id, creation.ticket_id, TicketStatus.CLOSED, closed_at, closed_at
                )
                assert await apply_status_change(connection, change) is StatusChangeResult.APPLIED

            async with company_transaction(engine, creation.company_id) as connection:
                assert not await apply_ticket_creation(connection, creation)
                result = await connection.execute(text("""
                    SELECT status, closed_at, last_status_event_at, policy, schedule
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == ("closed", closed_at, closed_at, creation.policy, creation.schedule)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_ticket_creation_respects_database_company_context(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            with pytest.raises(DBAPIError) as error:
                async with company_transaction(engine, uuid4()) as connection:
                    await apply_ticket_creation(connection, ticket_creation)
            assert error.value.orig.sqlstate == "42501"

            async with company_transaction(engine, ticket_creation.company_id) as connection:
                assert await apply_ticket_creation(connection, ticket_creation)
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize("level", [EscalationLevel.L1, EscalationLevel.L2])
def test_ticket_assignment_stores_operator_and_line_without_changing_deadlines(
    migrated_database_dsn: str, ticket_creation: TicketCreation, level: EscalationLevel,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = ticket_creation
        operator = uuid4()
        assigned_at = creation.created_at + timedelta(minutes=5)
        assignment = TicketAssignment(creation.company_id, creation.ticket_id, operator, level, assigned_at)
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                await apply_ticket_creation(connection, creation)
                assert await apply_ticket_assignment(connection, assignment)
                result = await connection.execute(text("""
                    SELECT assigned_operator_id, escalation_level, last_status_event_at,
                           frt_deadline, ttr_deadline
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == (
                    operator, level.value, creation.occurred_at,
                    creation.created_at + timedelta(minutes=20),
                    creation.created_at + timedelta(minutes=60),
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_ticket_assignment_from_a_previous_cycle_is_ignored(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = ticket_creation
        assignment = TicketAssignment(
            creation.company_id, creation.ticket_id, uuid4(), EscalationLevel.L1,
            creation.created_at - timedelta(seconds=1),
        )
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                await apply_ticket_creation(connection, creation)
                assert not await apply_ticket_assignment(connection, assignment)
                assert await connection.scalar(text("""
                    SELECT assigned_operator_id FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id}) is None
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize(("minutes_to_escalation", "minutes_to_check"), [(20, 55), (70, 70)])
def test_ticket_escalation_uses_second_line_limits_with_different_timer_starts(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
    minutes_to_escalation: int, minutes_to_check: int,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = ticket_creation
        start = creation.created_at
        escalated_at = start + timedelta(minutes=minutes_to_escalation)
        escalation = TicketEscalation(creation.company_id, creation.ticket_id, escalated_at)
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                await apply_ticket_creation(connection, creation)
                await apply_ticket_assignment(connection, TicketAssignment(
                    creation.company_id, creation.ticket_id, uuid4(), EscalationLevel.L1, start
                ))
                await connection.execute(text("""
                    UPDATE analytics.ticket_state
                    SET first_response_at = :responded
                    WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id, "responded": start + timedelta(minutes=5)})
                assert await apply_ticket_escalation(connection, escalation)
                result = await connection.execute(text("""
                    SELECT escalation_level, assigned_operator_id, escalated_at, first_response_at,
                           cycle_started_at, last_status_event_at, frt_deadline, ttr_deadline, next_check_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == (
                    "l2", None, escalated_at, None, start, creation.occurred_at,
                    escalated_at + timedelta(minutes=50), start + timedelta(minutes=90),
                    start + timedelta(minutes=minutes_to_check),
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_ticket_escalation_preserves_a_second_line_operator_already_assigned(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = ticket_creation
        operator = uuid4()
        escalated_at = creation.created_at + timedelta(minutes=20)
        escalation = TicketEscalation(creation.company_id, creation.ticket_id, escalated_at)
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                await apply_ticket_creation(connection, creation)
                assert await apply_ticket_assignment(connection, TicketAssignment(
                    creation.company_id, creation.ticket_id, operator, EscalationLevel.L2,
                    escalated_at + timedelta(minutes=5),
                ))
                assert await apply_ticket_escalation(connection, escalation)
                assert not await apply_ticket_escalation(connection, escalation)
                assert not await apply_ticket_assignment(connection, TicketAssignment(
                    creation.company_id, creation.ticket_id, uuid4(), EscalationLevel.L1,
                    escalated_at - timedelta(seconds=1),
                ))
                result = await connection.execute(text("""
                    SELECT escalation_level, assigned_operator_id, escalated_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == ("l2", operator, escalated_at)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_assignment_and_escalation_cannot_change_another_company(
    migrated_database_dsn: str, ticket_creation: TicketCreation,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        creation = ticket_creation
        other_company = uuid4()
        try:
            async with company_transaction(engine, creation.company_id) as connection:
                await apply_ticket_creation(connection, creation)
            async with company_transaction(engine, other_company) as connection:
                assert not await apply_ticket_assignment(connection, TicketAssignment(
                    other_company, creation.ticket_id, uuid4(), EscalationLevel.L2, creation.created_at
                ))
                assert not await apply_ticket_escalation(connection, TicketEscalation(
                    other_company, creation.ticket_id, creation.created_at
                ))
            async with company_transaction(engine, creation.company_id) as connection:
                result = await connection.execute(text("""
                    SELECT escalation_level, assigned_operator_id, escalated_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": creation.ticket_id})
                assert result.one() == ("l1", None, None)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_repository_ticket_events_apply_the_complete_lifecycle(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, ticket_id = uuid4(), uuid4()
        closed_at = datetime(2026, 11, 19, 10, 45, tzinfo=UTC)
        try:
            for name in ("created", "status_changed", "assigned", "escalated", "closed"):
                fixture = "status_changed" if name == "closed" else name
                event = json.loads((CONTRACT_EXAMPLES / f"analytics_ticket_{fixture}.json").read_bytes())
                occurred = datetime.fromisoformat(event["occurred_at"])
                payload = {**event["payload"], "ticket_id": str(ticket_id)}
                if name == "closed":
                    occurred = closed_at
                    payload.update(old_status="in_progress", new_status="closed", changed_at=occurred.isoformat())
                operation = decode_ticket_event(
                    event["event_type"], company_id=company_id, occurred_at=occurred, payload=payload
                )
                assert operation is not None
                async with company_transaction(engine, company_id) as connection:
                    assert await apply_ticket_event(connection, operation)

            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(text("""
                    SELECT status, escalation_level, assigned_operator_id, escalated_at,
                           frt_deadline, ttr_deadline, closed_at, next_check_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert result.one() == (
                    "closed", "l2", None, datetime(2026, 11, 19, 10, 40, tzinfo=UTC),
                    datetime(2026, 11, 19, 10, 45, tzinfo=UTC),
                    datetime(2026, 11, 19, 10, 58, 12, tzinfo=UTC), closed_at, None,
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize("name", ["status_changed", "assigned", "escalated"])
def test_ticket_event_without_creation_can_be_retried(migrated_database_dsn: str, name: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, ticket_id = uuid4(), uuid4()
        event = json.loads((CONTRACT_EXAMPLES / f"analytics_ticket_{name}.json").read_bytes())
        operation = decode_ticket_event(
            event["event_type"],
            company_id=company_id,
            occurred_at=datetime.fromisoformat(event["occurred_at"]),
            payload={**event["payload"], "ticket_id": str(ticket_id)},
        )
        assert operation is not None
        try:
            with pytest.raises(TicketStateNotReady):
                async with company_transaction(engine, company_id) as connection:
                    await apply_ticket_event(connection, operation)
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize("new_status", [TicketStatus.CLOSED, TicketStatus.WAITING_CLIENT])
def test_status_transition_updates_closure_and_keeps_current_cycle(
    migrated_database_dsn: str, new_status: TicketStatus,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        started = datetime(2026, 12, 3, 10, tzinfo=UTC)
        changed = started + timedelta(minutes=5)
        occurred = changed + timedelta(seconds=3)
        next_check = started + timedelta(minutes=15)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started, next_check)
                change = TicketStatusChange(company_id, ticket_id, new_status, changed, occurred)
                assert await apply_status_change(connection, change) is StatusChangeResult.APPLIED

            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(text("""
                    SELECT status, closed_at, cycle_started_at, next_check_at, last_status_event_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                expected_closed = changed if new_status is TicketStatus.CLOSED else None
                expected_check = None if new_status is TicketStatus.CLOSED else next_check
                assert result.one() == (new_status.value, expected_closed, started, expected_check, occurred)
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("reopened_at", "warning_offset"),
    [
        (datetime(2026, 12, 7, 9, tzinfo=UTC), timedelta(minutes=14)),
        (datetime(2026, 12, 6, 19, tzinfo=UTC), timedelta(0)),
    ],
)
def test_reopening_resets_timers_and_recalculates_using_saved_first_line_policy(
    migrated_database_dsn: str, reopened_at: datetime, warning_offset: timedelta,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        started = datetime(2026, 12, 3, 10, tzinfo=UTC)
        monday_open = datetime(2026, 12, 7, 9, tzinfo=UTC)
        occurred = reopened_at + timedelta(seconds=2)
        policy = {
            "l1": {"frt_limit_minutes": 20, "ttr_limit_minutes": 60},
            "l2": {"frt_limit_minutes": 50, "ttr_limit_minutes": 90},
        }
        schedule = {
            "timezone": "Europe/Moscow",
            "days": [
                {"day_of_week": 1, "is_working_day": True, "start_time": "12:00", "end_time": "18:00"}
            ],
        }
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started)
                await connection.execute(text("""
                    UPDATE analytics.ticket_state
                    SET status = 'closed', escalation_level = 'l2', assigned_operator_id = :operator,
                        escalated_at = :started, first_response_at = :started, closed_at = :started,
                        frt_deadline = :started, ttr_deadline = :started,
                        frt_breach_notified = TRUE, ttr_breach_notified = TRUE,
                        policy = CAST(:policy AS jsonb), schedule = CAST(:schedule AS jsonb)
                    WHERE ticket_id = :ticket_id
                """), {
                    "ticket_id": ticket_id, "operator": uuid4(), "started": started,
                    "policy": json.dumps(policy), "schedule": json.dumps(schedule),
                })
                change = TicketStatusChange(company_id, ticket_id, TicketStatus.NEW, reopened_at, occurred)
                assert await apply_status_change(connection, change) is StatusChangeResult.APPLIED

            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(text("""
                    SELECT status, escalation_level, assigned_operator_id, escalated_at,
                           first_response_at, closed_at, frt_breach_notified, ttr_breach_notified,
                           cycle_started_at, frt_deadline, ttr_deadline, next_check_at,
                           last_status_event_at, policy, schedule
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert result.one() == (
                    "new", "l1", None, None, None, None, False, False, reopened_at,
                    monday_open + timedelta(minutes=20), monday_open + timedelta(minutes=60),
                    monday_open + warning_offset, occurred, policy, schedule,
                )
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_status_change_ignores_events_older_than_latest_applied_status(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        started = datetime(2026, 12, 3, 10, tzinfo=UTC)
        newer = started + timedelta(minutes=10)
        older = newer - timedelta(microseconds=1)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started)
                close = TicketStatusChange(company_id, ticket_id, TicketStatus.CLOSED, newer, newer)
                assert await apply_status_change(connection, close) is StatusChangeResult.APPLIED
                late = TicketStatusChange(company_id, ticket_id, TicketStatus.NEW, older, older)
                assert await apply_status_change(connection, late) is StatusChangeResult.STALE
                result = await connection.execute(text("""
                    SELECT status, closed_at, last_status_event_at FROM analytics.ticket_state
                    WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert result.one() == ("closed", newer, newer)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_status_change_does_not_update_another_company_or_create_missing_ticket(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, other_company_id = uuid4(), uuid4()
        started = datetime(2026, 12, 3, 10, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started)
                missing = TicketStatusChange(company_id, uuid4(), TicketStatus.CLOSED, started, started)
                assert await apply_status_change(connection, missing) is StatusChangeResult.NOT_FOUND
                wrong_company = TicketStatusChange(
                    other_company_id, ticket_id, TicketStatus.CLOSED, started, started
                )
                assert await apply_status_change(connection, wrong_company) is StatusChangeResult.NOT_FOUND

            async with company_transaction(engine, other_company_id) as connection:
                invisible = TicketStatusChange(other_company_id, ticket_id, TicketStatus.CLOSED, started, started)
                assert await apply_status_change(connection, invisible) is StatusChangeResult.NOT_FOUND

            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(text("""
                    SELECT status FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id}) == "new"
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_event_once_commits_changes_and_skips_duplicate(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id, ticket_id = uuid4(), uuid4(), uuid4()

        async def apply_event(connection: AsyncConnection) -> None:
            await insert_ticket_state(connection, company_id, datetime.now(UTC), ticket_id=ticket_id)

        async def unexpected_handler(_connection: AsyncConnection) -> None:
            pytest.fail("the duplicate event called the handler again")

        try:
            assert await process_event_once(engine, event_id, company_id, apply_event) is True
            assert await process_event_once(engine, event_id, company_id, unexpected_handler) is False
            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(
                    text("SELECT ticket_id FROM analytics.ticket_state WHERE ticket_id = :ticket_id"),
                    {"ticket_id": ticket_id},
                ) == ticket_id
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_event_once_rolls_back_handler_changes_and_can_retry(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id, ticket_id = uuid4(), uuid4(), uuid4()

        async def apply_event(connection: AsyncConnection) -> None:
            await insert_ticket_state(connection, company_id, datetime.now(UTC), ticket_id=ticket_id)

        async def failing_handler(connection: AsyncConnection) -> None:
            await apply_event(connection)
            raise ValueError("handler failed")

        try:
            with pytest.raises(ValueError, match="handler failed"):
                await process_event_once(engine, event_id, company_id, failing_handler)

            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(
                    text("SELECT event_id FROM analytics.processed_events WHERE event_id = :event_id"),
                    {"event_id": event_id},
                ) is None
                assert await connection.scalar(
                    text("SELECT ticket_id FROM analytics.ticket_state WHERE ticket_id = :ticket_id"),
                    {"ticket_id": ticket_id},
                ) is None

            assert await process_event_once(engine, event_id, company_id, apply_event) is True
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_event_once_applies_one_of_two_concurrent_deliveries(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id = uuid4(), uuid4()
        handler_entered = asyncio.Event()
        second_started = asyncio.Event()
        handler_calls = 0

        async def apply_event(_connection: AsyncConnection) -> None:
            nonlocal handler_calls
            handler_calls += 1
            handler_entered.set()
            await second_started.wait()

        async def process_second_delivery() -> bool:
            await handler_entered.wait()
            second_started.set()
            return await process_event_once(engine, event_id, company_id, apply_event)

        try:
            async with asyncio.timeout(5):
                async with asyncio.TaskGroup() as deliveries:
                    first = deliveries.create_task(
                        process_event_once(engine, event_id, company_id, apply_event)
                    )
                    second = deliveries.create_task(process_second_delivery())
            assert first.result() is True
            assert second.result() is False
            assert handler_calls == 1
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_delivery_acknowledges_after_the_transaction_commits(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id, ticket_id = uuid4(), uuid4(), uuid4()

        async def apply_event(connection: AsyncConnection) -> None:
            await insert_ticket_state(connection, company_id, datetime.now(UTC), ticket_id=ticket_id)

        async def check_committed_rows() -> None:
            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(
                    text("SELECT event_id FROM analytics.processed_events WHERE event_id = :event_id"),
                    {"event_id": event_id},
                ) == event_id
                assert await connection.scalar(
                    text("SELECT ticket_id FROM analytics.ticket_state WHERE ticket_id = :ticket_id"),
                    {"ticket_id": ticket_id},
                ) == ticket_id

        acknowledge = AsyncMock(side_effect=check_committed_rows)

        try:
            assert await process_delivery(
                engine, event_id, company_id, apply_event, acknowledge=acknowledge
            ) is True
            acknowledge.assert_awaited_once_with()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_delivery_acknowledges_a_duplicate_without_running_the_handler(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id = uuid4(), uuid4()
        apply_event = AsyncMock()
        first_acknowledge = AsyncMock()
        duplicate_acknowledge = AsyncMock()

        try:
            assert await process_delivery(
                engine, event_id, company_id, apply_event, acknowledge=first_acknowledge
            ) is True
            assert await process_delivery(
                engine, event_id, company_id, apply_event, acknowledge=duplicate_acknowledge
            ) is False
            apply_event.assert_awaited_once()
            first_acknowledge.assert_awaited_once_with()
            duplicate_acknowledge.assert_awaited_once_with()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_delivery_does_not_acknowledge_a_failed_handler(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id = uuid4(), uuid4()
        failing_handler = AsyncMock(side_effect=ValueError("handler failed"))
        acknowledge = AsyncMock()

        try:
            with pytest.raises(ValueError, match="handler failed"):
                await process_delivery(
                    engine, event_id, company_id, failing_handler, acknowledge=acknowledge
                )
            failing_handler.assert_awaited_once()
            acknowledge.assert_not_called()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_process_delivery_does_not_reapply_after_acknowledgement_fails(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id = uuid4(), uuid4()
        apply_event = AsyncMock()
        failing_acknowledge = AsyncMock(side_effect=ConnectionError("ack failed"))
        retry_acknowledge = AsyncMock()

        try:
            with pytest.raises(ConnectionError, match="ack failed"):
                await process_delivery(
                    engine, event_id, company_id, apply_event, acknowledge=failing_acknowledge
                )
            assert await process_delivery(
                engine, event_id, company_id, apply_event, acknowledge=retry_acknowledge
            ) is False
            apply_event.assert_awaited_once()
            failing_acknowledge.assert_awaited_once_with()
            retry_acknowledge.assert_awaited_once_with()
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.fixture
def consumer_broker_url() -> str:
    url = os.environ.get("SLA_TEST_AMQP_URL")
    if not url:
        pytest.skip("SLA_TEST_AMQP_URL must point to a dedicated RabbitMQ test broker")
    return url


def test_consumer_acknowledges_duplicate_deliveries_without_applying_them_again(
    migrated_database_dsn: str, consumer_broker_url: str,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")

    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id = uuid4(), uuid4()
        apply_event = AsyncMock()
        outcomes = []
        all_deliveries_processed = asyncio.Event()

        async def dispatch(message) -> None:
            assert message.body == b"test event"
            outcomes.append(await process_delivery(
                engine, event_id, company_id, apply_event, acknowledge=message.ack
            ))
            if len(outcomes) == 2:
                all_deliveries_processed.set()

        try:
            async with asyncio.timeout(10):
                async with await aio_pika.connect_robust(consumer_broker_url) as connection:
                    publish_channel = await connection.channel()
                    queue = await publish_channel.declare_queue(exclusive=True)
                    for _ in range(2):
                        await publish_channel.default_exchange.publish(
                            aio_pika.Message(b"test event"), routing_key=queue.name
                        )

                    async with asyncio.TaskGroup() as listeners:
                        listener = listeners.create_task(
                            consume_deliveries(connection, queue.name, dispatch, prefetch_count=1)
                        )
                        await all_deliveries_processed.wait()
                        listener.cancel()

                    assert await queue.get(fail=False) is None
            assert outcomes == [True, False]
            apply_event.assert_awaited_once()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_consumer_channel_releases_unacknowledged_delivery_after_a_failure(
    migrated_database_dsn: str, consumer_broker_url: str,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")

    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id = uuid4(), uuid4()
        failing_handler = AsyncMock(side_effect=ValueError("handler failed"))

        async def dispatch(message) -> None:
            await process_delivery(
                engine, event_id, company_id, failing_handler, acknowledge=message.ack
            )

        try:
            async with asyncio.timeout(10):
                async with await aio_pika.connect_robust(consumer_broker_url) as connection:
                    publish_channel = await connection.channel()
                    queue = await publish_channel.declare_queue(exclusive=True)
                    await publish_channel.default_exchange.publish(
                        aio_pika.Message(b"test failure"), routing_key=queue.name
                    )

                    with pytest.raises(ValueError, match="handler failed"):
                        await consume_deliveries(connection, queue.name, dispatch)

                    message = await queue.get(timeout=5)
                    assert message.redelivered
                    assert message.body == b"test failure"
                    apply_event = AsyncMock()
                    assert await process_delivery(
                        engine, event_id, company_id, apply_event, acknowledge=message.ack
                    ) is True
                    apply_event.assert_awaited_once()
                    assert await queue.get(fail=False) is None
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_consumer_pipeline_applies_an_event_once_and_routes_invalid_json_to_dlq(
    migrated_database_dsn: str, consumer_broker_url: str,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")

    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, event_id, ticket_id = uuid4(), uuid4(), uuid4()
        applied = 0

        async def apply_event(connection: AsyncConnection, envelope: EventEnvelope) -> None:
            nonlocal applied
            applied += 1
            assert envelope.event_id == event_id
            assert envelope.company_id == company_id
            await insert_ticket_state(connection, company_id, datetime.now(UTC), ticket_id=ticket_id)

        decode = partial(decode_event, handlers={"ticket.created": apply_event})

        try:
            async with asyncio.timeout(10):
                async with await aio_pika.connect_robust(consumer_broker_url) as connection:
                    publish_channel = await connection.channel()
                    queue = await publish_channel.declare_queue(
                        f"sla-pipeline-test-{uuid4()}", exclusive=True
                    )
                    dead_letters = await publish_channel.declare_queue(f"{queue.name}.dlq", exclusive=True)
                    envelope = {
                        "event_id": str(event_id),
                        "event_type": "ticket.created",
                        "schema_version": 1,
                        "occurred_at": "2026-12-03T10:15:30Z",
                        "company_id": str(company_id),
                        "correlation_id": str(uuid4()),
                        "payload": {},
                    }
                    event = json.dumps(envelope).encode()
                    unsupported = json.dumps({**envelope, "schema_version": 2}).encode()
                    for body in (event, event, b"{", unsupported):
                        await publish_channel.default_exchange.publish(
                            aio_pika.Message(body), routing_key=queue.name
                        )

                    async with dead_letters.iterator() as rejected:
                        async with asyncio.TaskGroup() as listeners:
                            listener = listeners.create_task(
                                consume_events(connection, queue.name, engine, decode, prefetch_count=1)
                            )
                            for rejected_body in (b"{", unsupported):
                                message = await anext(rejected)
                                assert message.body == rejected_body
                                await message.ack()
                            listener.cancel()

            assert applied == 1
            async with company_transaction(engine, company_id) as connection:
                assert await connection.scalar(
                    text("SELECT ticket_id FROM analytics.ticket_state WHERE ticket_id = :ticket_id"),
                    {"ticket_id": ticket_id},
                ) == ticket_id
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_ticket_state_preserves_snapshots_and_unset_timers(migrated_database_dsn: str) -> None:
    async def check_state() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        started_at = datetime(2026, 11, 27, 6, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started_at)
                row = await connection.execute(
                    text("""
                        SELECT cycle_started_at, policy, schedule, frt_deadline, ttr_deadline,
                               frt_breach_notified, ttr_breach_notified, next_check_at, updated_at
                        FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                    """),
                    {"ticket_id": ticket_id},
                )
                state = row.mappings().one()
                assert state["cycle_started_at"] == started_at
                assert state["policy"] == {"frt_limit_minutes": 15}
                assert state["schedule"] == {"timezone": "Europe/Moscow"}
                assert state["frt_deadline"] is None
                assert state["ttr_deadline"] is None
                assert state["next_check_at"] is None
                assert state["frt_breach_notified"] is False
                assert state["ttr_breach_notified"] is False
                assert state["updated_at"].utcoffset() is not None
        finally:
            await engine.dispose()

    asyncio.run(check_state())


def test_ticket_state_isolates_companies_even_for_table_owner(migrated_database_dsn: str) -> None:
    async def check_isolation() -> None:
        engine = create_db_engine(migrated_database_dsn)
        first_company, second_company = uuid4(), uuid4()
        started_at = datetime(2026, 11, 27, 6, tzinfo=UTC)
        try:
            async with company_transaction(engine, first_company) as connection:
                first_ticket = await insert_ticket_state(connection, first_company, started_at)
            async with company_transaction(engine, second_company) as connection:
                await insert_ticket_state(connection, second_company, started_at)

            select_tickets = text("SELECT ticket_id FROM analytics.ticket_state")
            async with company_transaction(engine, first_company) as connection:
                assert (await connection.scalars(select_tickets)).all() == [first_ticket]
            async with analytics_transaction(engine) as connection:
                assert (await connection.scalars(select_tickets)).all() == []

            with pytest.raises(DBAPIError) as error:
                async with company_transaction(engine, first_company) as connection:
                    await insert_ticket_state(connection, second_company, started_at)
            assert error.value.orig.sqlstate == "42501"
        finally:
            await engine.dispose()

    asyncio.run(check_isolation())


def test_ticket_state_supports_claiming_due_tickets(migrated_database_dsn: str) -> None:
    async def check_due_tickets() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        now = datetime(2026, 11, 27, 6, tzinfo=UTC)
        minute = timedelta(minutes=1)
        claim_due = text("""
            SELECT ticket_id FROM analytics.ticket_state
            WHERE company_id = :company_id AND next_check_at <= :now
            ORDER BY next_check_at LIMIT 1 FOR UPDATE SKIP LOCKED
        """)
        parameters = {"company_id": company_id, "now": now}
        try:
            async with company_transaction(engine, company_id) as connection:
                first = await insert_ticket_state(connection, company_id, now, now - minute)
                second = await insert_ticket_state(connection, company_id, now, now)
                await insert_ticket_state(connection, company_id, now)
                await insert_ticket_state(connection, company_id, now, now + minute)
                result = await connection.execute(
                    text("""
                        SELECT indexname, indexdef FROM pg_indexes
                        WHERE schemaname = 'analytics' AND tablename = 'ticket_state'
                    """)
                )
                indexes = dict(result.tuples().all())
                assert "(next_check_at) WHERE (next_check_at IS NOT NULL)" in indexes[
                    "ix_ticket_state_next_check_at"
                ]
                assert "(company_id, status)" in indexes["ix_ticket_state_company_status"]

            async with company_transaction(engine, company_id) as first_worker:
                assert await first_worker.scalar(claim_due, parameters) == first
                async with company_transaction(engine, company_id) as second_worker:
                    assert await second_worker.scalar(claim_due, parameters) == second
                    async with company_transaction(engine, company_id) as third_worker:
                        assert await third_worker.scalar(claim_due, parameters) is None
        finally:
            await engine.dispose()

    asyncio.run(check_due_tickets())


def test_ticket_state_rejects_duplicate_ticket_id(migrated_database_dsn: str) -> None:
    async def check_unique_ticket() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        started_at = datetime(2026, 11, 27, 6, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started_at)

            with pytest.raises(IntegrityError) as error:
                async with company_transaction(engine, company_id) as connection:
                    await insert_ticket_state(
                        connection, company_id, started_at, ticket_id=ticket_id
                    )
            assert error.value.orig.sqlstate == "23505"
        finally:
            await engine.dispose()

    asyncio.run(check_unique_ticket())


def test_ticket_state_updates_persist_after_transaction(migrated_database_dsn: str) -> None:
    async def check_updates() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        started_at = datetime(2026, 11, 27, 6, tzinfo=UTC)
        deadline = started_at + timedelta(minutes=15)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, started_at)
            parameters = {"ticket_id": ticket_id, "deadline": deadline}
            async with company_transaction(engine, company_id) as connection:
                await connection.execute(
                    text("""
                        UPDATE analytics.ticket_state
                        SET frt_deadline = :deadline, frt_breach_notified = true
                        WHERE ticket_id = :ticket_id
                    """),
                    parameters,
                )
            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(
                    text("""
                        SELECT frt_deadline, frt_breach_notified
                        FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                    """),
                    {"ticket_id": ticket_id},
                )
                assert result.one() == (deadline, True)
        finally:
            await engine.dispose()

    asyncio.run(check_updates())


def test_ticket_state_rejects_changing_the_owning_company(migrated_database_dsn: str) -> None:
    async def check_update_policy() -> None:
        engine = create_db_engine(migrated_database_dsn)
        first_company, second_company = uuid4(), uuid4()
        started_at = datetime(2026, 11, 27, 6, tzinfo=UTC)
        try:
            async with company_transaction(engine, first_company) as connection:
                ticket_id = await insert_ticket_state(connection, first_company, started_at)

            with pytest.raises(DBAPIError) as error:
                async with company_transaction(engine, first_company) as connection:
                    await connection.execute(
                        text("""
                            UPDATE analytics.ticket_state SET company_id = :company_id
                            WHERE ticket_id = :ticket_id
                        """),
                        {"company_id": second_company, "ticket_id": ticket_id},
                    )
            assert error.value.orig.sqlstate == "42501"
        finally:
            await engine.dispose()

    asyncio.run(check_update_policy())


INSERT_RESPONSE_WAIT = text("""
    INSERT INTO analytics.response_times (company_id, ticket_id, client_message_id, client_message_at)
    VALUES (:company_id, :ticket_id, :client_message_id, :client_message_at)
    RETURNING id
""")


def response_wait_data(company_id: UUID) -> dict[str, UUID | datetime | None]:
    return {
        "company_id": company_id,
        "ticket_id": uuid4(),
        "client_message_id": uuid4(),
        "client_message_at": datetime(2026, 11, 27, 9, tzinfo=UTC),
    }


def test_response_times_store_separate_unanswered_messages(migrated_database_dsn: str) -> None:
    async def check_pending() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        message = response_wait_data(company_id)
        try:
            async with company_transaction(engine, company_id) as connection:
                first = await connection.scalar(INSERT_RESPONSE_WAIT, message)
                second = await connection.scalar(
                    INSERT_RESPONSE_WAIT, {**message, "client_message_id": uuid4()}
                )
                assert isinstance(first, int)
                assert isinstance(second, int)
                assert second > first

                result = await connection.execute(
                    text("""
                        SELECT client_message_at, answered_at, wait_minutes
                        FROM analytics.response_times WHERE ticket_id = :ticket_id ORDER BY id
                    """),
                    {"ticket_id": message["ticket_id"]},
                )
                assert result.all() == [(message["client_message_at"], None, None)] * 2
        finally:
            await engine.dispose()

    asyncio.run(check_pending())


@pytest.mark.parametrize("wait_minutes", [Decimal("0.00"), Decimal("12.25")])
def test_response_times_preserve_answer_and_working_minutes(
    migrated_database_dsn: str, wait_minutes: Decimal
) -> None:
    async def check_response() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        message = response_wait_data(company_id)
        answered_at = datetime(2026, 11, 27, 9, 12, 15, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                row_id = await connection.scalar(INSERT_RESPONSE_WAIT, message)

            async with company_transaction(engine, company_id) as connection:
                await connection.execute(
                    text("""
                        UPDATE analytics.response_times
                        SET answered_at = :answered_at, wait_minutes = :wait_minutes
                        WHERE id = :id
                    """),
                    {"id": row_id, "answered_at": answered_at, "wait_minutes": wait_minutes},
                )

            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(
                    text("SELECT answered_at, wait_minutes FROM analytics.response_times WHERE id = :id"),
                    {"id": row_id},
                )
                answer_time, duration = result.one()
                assert answer_time == answered_at
                assert isinstance(duration, Decimal)
                assert duration == wait_minutes
        finally:
            await engine.dispose()

    asyncio.run(check_response())


@pytest.mark.parametrize("column", ["ticket_id", "client_message_id", "client_message_at"])
def test_response_times_require_message_metadata(
    migrated_database_dsn: str, column: str
) -> None:
    async def check_required_column() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        message = response_wait_data(company_id)
        message[column] = None
        try:
            with pytest.raises(IntegrityError) as error:
                async with company_transaction(engine, company_id) as connection:
                    await connection.execute(INSERT_RESPONSE_WAIT, message)
            assert error.value.orig.sqlstate == "23502"
            assert error.value.orig.diag.column_name == column
        finally:
            await engine.dispose()

    asyncio.run(check_required_column())


def test_response_times_isolate_company_reads_and_writes(migrated_database_dsn: str) -> None:
    async def check_isolation() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_a, company_b = uuid4(), uuid4()
        try:
            async with company_transaction(engine, company_a) as connection:
                await connection.execute(INSERT_RESPONSE_WAIT, response_wait_data(company_a))
            async with company_transaction(engine, company_b) as connection:
                await connection.execute(INSERT_RESPONSE_WAIT, response_wait_data(company_b))

            select_companies = text("SELECT company_id FROM analytics.response_times")
            async with company_transaction(engine, company_a) as connection:
                assert (await connection.scalars(select_companies)).all() == [company_a]
            async with company_transaction(engine, company_b) as connection:
                assert (await connection.scalars(select_companies)).all() == [company_b]
            async with analytics_transaction(engine) as connection:
                assert (await connection.scalars(select_companies)).all() == []

            with pytest.raises(DBAPIError) as error:
                async with company_transaction(engine, company_a) as connection:
                    await connection.execute(INSERT_RESPONSE_WAIT, response_wait_data(company_b))
            assert error.value.orig.sqlstate == "42501"
        finally:
            await engine.dispose()

    asyncio.run(check_isolation())


INSERT_SYNC_MARKER = text("INSERT INTO analytics.sync_state (key, value) VALUES (:key, :value)")
SELECT_SYNC_MARKER = text("SELECT value FROM analytics.sync_state WHERE key = :key")


def test_sync_state_returns_no_checkpoint_for_new_job(migrated_database_dsn: str) -> None:
    async def check_missing_checkpoint() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(SELECT_SYNC_MARKER, {"key": str(uuid4())}) is None
        finally:
            await engine.dispose()

    asyncio.run(check_missing_checkpoint())


def test_sync_state_persists_updated_checkpoint_for_one_job(migrated_database_dsn: str) -> None:
    async def check_update() -> None:
        engine = create_db_engine(migrated_database_dsn)
        job_key = f"tickets_watermark_{uuid4()}"
        other_job_key = f"other_watermark_{uuid4()}"
        initial = datetime(2026, 11, 27, 6, tzinfo=UTC)
        latest = initial + timedelta(minutes=30)
        try:
            async with analytics_transaction(engine) as connection:
                await connection.execute(
                    INSERT_SYNC_MARKER, {"key": job_key, "value": initial}
                )
                await connection.execute(
                    INSERT_SYNC_MARKER, {"key": other_job_key, "value": initial}
                )

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(SELECT_SYNC_MARKER, {"key": job_key}) == initial
                await connection.execute(
                    text("UPDATE analytics.sync_state SET value = :value WHERE key = :key"),
                    {"key": job_key, "value": latest},
                )

            async with analytics_transaction(engine) as connection:
                stored = await connection.scalar(SELECT_SYNC_MARKER, {"key": job_key})
                assert stored == latest
                assert stored.utcoffset() is not None
                assert await connection.scalar(SELECT_SYNC_MARKER, {"key": other_job_key}) == initial
        finally:
            await engine.dispose()

    asyncio.run(check_update())


@pytest.mark.parametrize(("invalid_field", "sqlstate"), [("key", "23505"), ("value", "23502")])
def test_sync_state_enforces_unique_keys_and_non_null_times(
    migrated_database_dsn: str, invalid_field: str, sqlstate: str
) -> None:
    async def check_constraints() -> None:
        engine = create_db_engine(migrated_database_dsn)
        watermark = datetime(2026, 11, 27, 6, tzinfo=UTC)
        key = str(uuid4())
        original = {"key": key, "value": watermark}
        try:
            async with analytics_transaction(engine) as connection:
                await connection.execute(INSERT_SYNC_MARKER, original)

            invalid = original if invalid_field == "key" else {"key": str(uuid4()), "value": None}
            with pytest.raises(IntegrityError) as error:
                async with analytics_transaction(engine) as connection:
                    await connection.execute(INSERT_SYNC_MARKER, invalid)
            assert error.value.orig.sqlstate == sqlstate

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(SELECT_SYNC_MARKER, {"key": key}) == watermark
        finally:
            await engine.dispose()

    asyncio.run(check_constraints())


def test_sync_state_requires_switching_to_analytics_role(migrated_database_dsn: str) -> None:
    async def check_login_access() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            with pytest.raises(DBAPIError) as error:
                async with engine.connect() as connection:
                    await connection.execute(SELECT_SYNC_MARKER, {"key": str(uuid4())})
            assert error.value.orig.sqlstate == "42501"
        finally:
            await engine.dispose()

    asyncio.run(check_login_access())
