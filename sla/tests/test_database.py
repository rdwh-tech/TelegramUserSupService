import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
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
from main import Settings, create_app
from message_processing import (
    MessageForSLA,
    MessageSender,
    close_client_waits,
    open_client_wait,
    record_first_response,
)
from message_rating_events import (
    MessageTicketNotReady,
    apply_message_rating_event,
    decode_message_rating_event,
)
from rating_processing import TicketRating, record_ticket_rating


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


def test_readiness_can_query_database_using_analytics_role(database_dsn: str) -> None:
    settings = Settings(db_dsn=SecretStr(database_dsn))

    with TestClient(create_app(settings)) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_database_login_failure_does_not_fail_health(database_dsn: str) -> None:
    invalid_url = make_url(database_dsn).set(password="invalid-sla-test-password")
    settings = Settings(
        db_dsn=SecretStr(invalid_url.render_as_string(hide_password=False))
    )

    with TestClient(create_app(settings)) as client:
        readiness = client.get("/ready")
        health = client.get("/health")

    assert readiness.status_code == 503
    assert readiness.json() == {"status": "not_ready"}
    assert health.status_code == 200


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


@pytest.mark.parametrize(
    ("sender", "has_text"),
    [("client", True), ("system", True), ("operator", False)],
)
def test_message_without_operator_text_does_not_finish_first_response_timer(
    migrated_database_dsn: str, sender: MessageSender, has_text: bool,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        start = datetime(2026, 12, 3, 10, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, start)
                message = MessageForSLA(company_id, ticket_id, sender, has_text, "l1", start)
                assert not await record_first_response(connection, message)
                first_response = await connection.scalar(text("""
                    SELECT first_response_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert first_response is None
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_first_response_keeps_the_earliest_text_despite_duplicate_or_late_deliveries(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        start = datetime(2026, 12, 3, 10, tzinfo=UTC)
        delivered_first = start + timedelta(minutes=5)
        true_first = start + timedelta(minutes=2)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, start)
                def operator_message(at: datetime) -> MessageForSLA:
                    return MessageForSLA(company_id, ticket_id, "operator", True, "l1", at)

                assert await record_first_response(connection, operator_message(delivered_first))
                assert not await record_first_response(connection, operator_message(delivered_first))
                assert not await record_first_response(
                    connection, operator_message(delivered_first + timedelta(minutes=1))
                )
                assert await record_first_response(connection, operator_message(true_first))
                assert not await record_first_response(
                    connection, operator_message(start - timedelta(microseconds=1))
                )

            async with company_transaction(engine, company_id) as connection:
                first_response = await connection.scalar(text("""
                    SELECT first_response_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert first_response == true_first
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_first_response_uses_the_current_line_and_escalation_time(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        start = datetime(2026, 12, 3, 10, tzinfo=UTC)
        escalated_at = start + timedelta(minutes=10)
        response_at = escalated_at + timedelta(minutes=2)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, start)
                await connection.execute(text("""
                    UPDATE analytics.ticket_state
                    SET escalation_level = 'l2', escalated_at = :escalated_at
                    WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id, "escalated_at": escalated_at})
                before_escalation = MessageForSLA(
                    company_id, ticket_id, "operator", True, "l2", escalated_at - timedelta(seconds=1)
                )
                wrong_line = MessageForSLA(company_id, ticket_id, "operator", True, "l1", response_at)
                response = MessageForSLA(company_id, ticket_id, "operator", True, "l2", response_at)

                assert not await record_first_response(connection, before_escalation)
                assert not await record_first_response(connection, wrong_line)
                assert await record_first_response(connection, response)
                assert await connection.scalar(text("""
                    SELECT first_response_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id}) == response_at
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_delayed_first_response_must_belong_to_company_and_precede_closure(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, foreign_company = uuid4(), uuid4()
        start = datetime(2026, 12, 3, 10, tzinfo=UTC)
        closed_at = start + timedelta(minutes=10)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await insert_ticket_state(connection, company_id, start)
                await connection.execute(text("""
                    UPDATE analytics.ticket_state SET status = 'closed', closed_at = :closed_at
                    WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id, "closed_at": closed_at})
                own_late = MessageForSLA(
                    company_id, ticket_id, "operator", True, "l1", closed_at + timedelta(seconds=1)
                )
                foreign = MessageForSLA(foreign_company, ticket_id, "operator", True, "l1", start)
                own_earlier = MessageForSLA(company_id, ticket_id, "operator", True, "l1", start)
                assert not await record_first_response(connection, own_late)
                assert not await record_first_response(connection, foreign)
                assert await record_first_response(connection, own_earlier)
        finally:
            await engine.dispose()

    asyncio.run(check())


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


async def seed_art_ticket(
    connection: AsyncConnection, company_id: UUID, started_at: datetime, first_response_at: datetime,
) -> UUID:
    ticket_id = await insert_ticket_state(connection, company_id, started_at)
    await connection.execute(text("""
        UPDATE analytics.ticket_state
        SET first_response_at = :responded,
            schedule = '{
                "timezone": "Europe/Moscow",
                "days": [
                    {"day_of_week": 1, "is_working_day": true, "start_time": "09:00", "end_time": "18:00"},
                    {"day_of_week": 5, "is_working_day": true, "start_time": "09:00", "end_time": "18:00"}
                ]
            }'::jsonb
        WHERE ticket_id = :ticket_id
    """), {"ticket_id": ticket_id, "responded": first_response_at})
    return ticket_id


def test_art_wait_starts_only_after_first_response_and_is_stored_once(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, client_message_id = uuid4(), uuid4()
        start = datetime(2026, 12, 4, 14, tzinfo=UTC)
        first_response = start + timedelta(minutes=5)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await seed_art_ticket(connection, company_id, start, first_response)
                initial = MessageForSLA(company_id, ticket_id, "client", True, "l1", start)
                system = MessageForSLA(
                    company_id, ticket_id, "system", True, "l1", first_response + timedelta(minutes=1)
                )
                follow_up = MessageForSLA(
                    company_id, ticket_id, "client", False, "l1", first_response + timedelta(minutes=2)
                )
                assert not await open_client_wait(connection, initial, message_id=uuid4())
                assert not await open_client_wait(connection, system, message_id=uuid4())
                assert await open_client_wait(connection, follow_up, message_id=client_message_id)
                assert not await open_client_wait(connection, follow_up, message_id=client_message_id)

            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(text("""
                    SELECT client_message_id, client_message_at, answered_at, wait_minutes
                    FROM analytics.response_times WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert result.all() == [(client_message_id, follow_up.created_at, None, None)]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_art_attachment_reply_closes_prior_waits_and_counts_only_working_hours(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        start = datetime(2026, 12, 4, 14, tzinfo=UTC)
        reply_at = datetime(2026, 12, 7, 6, 10, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await seed_art_ticket(connection, company_id, start, start)
                times = (
                    datetime(2026, 12, 4, 14, 55, tzinfo=UTC),
                    datetime(2026, 12, 4, 14, 58, 30, tzinfo=UTC),
                    reply_at + timedelta(minutes=1),
                )
                for sent_at in times:
                    request = MessageForSLA(company_id, ticket_id, "client", True, "l1", sent_at)
                    assert await open_client_wait(connection, request, message_id=uuid4())

                reply = MessageForSLA(company_id, ticket_id, "operator", False, "l1", reply_at)
                assert await close_client_waits(connection, reply) == 2
                assert await close_client_waits(connection, reply) == 0

            async with company_transaction(engine, company_id) as connection:
                result = await connection.execute(text("""
                    SELECT client_message_at, answered_at, wait_minutes
                    FROM analytics.response_times
                    WHERE ticket_id = :ticket_id ORDER BY client_message_at
                """), {"ticket_id": ticket_id})
                assert result.all() == [
                    (times[0], reply_at, Decimal("15.00")),
                    (times[1], reply_at, Decimal("11.50")),
                    (times[2], None, None),
                ]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_art_delayed_reply_replaces_a_later_reply_and_is_company_scoped(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, other_company = uuid4(), uuid4()
        start = datetime(2026, 12, 4, 14, tzinfo=UTC)
        sent_at = start + timedelta(minutes=2)
        earlier = start + timedelta(minutes=8)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await seed_art_ticket(connection, company_id, start, start)
                request = MessageForSLA(company_id, ticket_id, "client", True, "l1", sent_at)
                assert await open_client_wait(connection, request, message_id=uuid4())
                later_reply = MessageForSLA(
                    company_id, ticket_id, "operator", True, "l1", start + timedelta(minutes=12)
                )
                assert await close_client_waits(connection, later_reply) == 1

            async with company_transaction(engine, other_company) as connection:
                foreign_reply = MessageForSLA(other_company, ticket_id, "operator", True, "l1", earlier)
                assert await close_client_waits(connection, foreign_reply) == 0

            async with company_transaction(engine, company_id) as connection:
                early_reply = MessageForSLA(company_id, ticket_id, "operator", True, "l1", earlier)
                assert await close_client_waits(connection, early_reply) == 1
                result = await connection.execute(text("""
                    SELECT answered_at, wait_minutes FROM analytics.response_times WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                assert result.one() == (earlier, Decimal("6.00"))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_art_reply_keeps_waits_from_before_reopening_unanswered(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        reopened_at = datetime(2026, 12, 4, 14, tzinfo=UTC)
        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await seed_art_ticket(connection, company_id, reopened_at, reopened_at)
                previous_wait = await connection.scalar(INSERT_RESPONSE_WAIT, {
                    "company_id": company_id,
                    "ticket_id": ticket_id,
                    "client_message_id": uuid4(),
                    "client_message_at": reopened_at - timedelta(minutes=5),
                })
                reply = MessageForSLA(
                    company_id, ticket_id, "operator", True, "l1", reopened_at + timedelta(minutes=1)
                )
                assert await close_client_waits(connection, reply) == 0
                assert await connection.scalar(text("""
                    SELECT answered_at FROM analytics.response_times WHERE id = :id
                """), {"id": previous_wait}) is None
        finally:
            await engine.dispose()

    asyncio.run(check())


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


@pytest.mark.parametrize("has_operator", [True, False])
def test_rating_fact_records_the_event_once_without_copying_the_score(
    migrated_database_dsn: str, has_operator: bool,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, ticket_id = uuid4(), uuid4()
        operator_id = uuid4() if has_operator else None
        rated_at = datetime(2026, 12, 3, 10, tzinfo=UTC)
        rating = TicketRating(
            company_id=company_id, ticket_id=ticket_id, score=5,
            handled_by_operator_id=operator_id, rated_at=rated_at,
        )
        try:
            async with company_transaction(engine, company_id) as connection:
                assert await record_ticket_rating(connection, rating)

            async with company_transaction(engine, company_id) as connection:
                assert not await record_ticket_rating(connection, rating)
                result = await connection.execute(text("""
                    SELECT * FROM analytics.ticket_rating_facts WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})
                record = result.mappings().one()
                assert dict(record) == {
                    "company_id": company_id,
                    "ticket_id": ticket_id,
                    "rated_at": rated_at,
                    "handled_by_operator_id": operator_id,
                }
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_rating_fact_is_visible_and_writable_only_with_company_context(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id, other_company, ticket_id = uuid4(), uuid4(), uuid4()
        rating = TicketRating(
            company_id=company_id, ticket_id=ticket_id, score=1,
            handled_by_operator_id=None, rated_at=datetime(2026, 12, 3, 10, tzinfo=UTC),
        )
        try:
            with pytest.raises(DBAPIError) as error:
                async with company_transaction(engine, other_company) as connection:
                    await record_ticket_rating(connection, rating)
            assert error.value.orig.sqlstate == "42501"

            async with company_transaction(engine, company_id) as connection:
                assert await record_ticket_rating(connection, rating)

            async with company_transaction(engine, other_company) as connection:
                assert await connection.scalar(text("""
                    SELECT count(*) FROM analytics.ticket_rating_facts WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id}) == 0
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_message_and_rating_events_update_frt_art_and_csat_together(
    migrated_database_dsn: str,
) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        example = json.loads((CONTRACT_EXAMPLES / "analytics_message_created.json").read_bytes())
        rating = json.loads((CONTRACT_EXAMPLES / "analytics_ticket_rated.json").read_bytes())
        first_reply_at = datetime(2026, 12, 4, 14, tzinfo=UTC)
        next_question_at = first_reply_at + timedelta(minutes=5)
        second_reply_at = next_question_at + timedelta(minutes=7)
        rated_at = second_reply_at + timedelta(minutes=4)

        try:
            async with company_transaction(engine, company_id) as connection:
                ticket_id = await seed_art_ticket(
                    connection, company_id, first_reply_at - timedelta(minutes=10), first_reply_at
                )
                await connection.execute(text("""
                    UPDATE analytics.ticket_state SET first_response_at = NULL
                    WHERE ticket_id = :ticket_id
                """), {"ticket_id": ticket_id})

                operator = {**example["payload"], "ticket_id": str(ticket_id)}
                first_reply = {**operator, "created_at": first_reply_at.isoformat()}
                question = {
                    **operator, "sender_type": "client", "sender_user_id": None,
                    "message_id": str(uuid4()), "created_at": next_question_at.isoformat(),
                    "is_first_operator_response": False,
                }
                second_reply = {
                    **operator, "message_id": str(uuid4()), "created_at": second_reply_at.isoformat(),
                    "is_first_operator_response": False,
                }
                rating_payload = {
                    **rating["payload"], "ticket_id": str(ticket_id), "rated_at": rated_at.isoformat(),
                }

                deliveries = [
                    ("message.created", first_reply, True),
                    ("message.created", question, True),
                    ("message.created", question, False),
                    ("message.created", second_reply, True),
                    ("message.created", second_reply, False),
                    ("ticket.rated", rating_payload, True),
                    ("ticket.rated", rating_payload, False),
                ]
                for event_type, payload, expected in deliveries:
                    operation = decode_message_rating_event(event_type, company_id=company_id, payload=payload)
                    assert operation is not None
                    assert await apply_message_rating_event(connection, operation) is expected

            async with company_transaction(engine, company_id) as connection:
                parameters = {"ticket_id": ticket_id}
                assert await connection.scalar(text("""
                    SELECT first_response_at
                    FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                """), parameters) == first_reply_at
                waits = await connection.execute(text("""
                    SELECT answered_at, wait_minutes FROM analytics.response_times
                    WHERE ticket_id = :ticket_id
                """), parameters)
                assert waits.all() == [(second_reply_at, Decimal("7.00"))]
                facts = await connection.execute(text("""
                    SELECT rated_at, handled_by_operator_id FROM analytics.ticket_rating_facts
                    WHERE ticket_id = :ticket_id
                """), parameters)
                assert facts.all() == [(rated_at, UUID(rating_payload["handled_by_operator_id"]))]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_message_without_ticket_state_can_be_retried(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        company_id = uuid4()
        event = json.loads((CONTRACT_EXAMPLES / "analytics_message_created.json").read_bytes())
        operation = decode_message_rating_event(
            event["event_type"], company_id=company_id,
            payload={**event["payload"], "ticket_id": str(uuid4())},
        )
        assert operation is not None
        try:
            with pytest.raises(MessageTicketNotReady):
                async with company_transaction(engine, company_id) as connection:
                    await apply_message_rating_event(connection, operation)
        finally:
            await engine.dispose()

    asyncio.run(check())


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
