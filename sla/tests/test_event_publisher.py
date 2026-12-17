import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

import event_publisher
from database import company_transaction, create_db_engine
from event_publisher import (
    OutgoingSLAEvent,
    build_metrics_updated,
    build_sla_breached,
    persist_and_publish_sla_events,
    publish_pending_sla_event,
    publish_sla_event,
    run_sla_outbox,
    running_sla_outbox,
)
from sla_math import SLAResult, SLAStatus, TimerResult


EXAMPLES = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"


@pytest.fixture
def metrics_example() -> dict:
    return json.loads((EXAMPLES / "api_sla_metrics_updated.json").read_bytes())


def event_ids(example: dict) -> dict[str, UUID]:
    return {
        "event_id": UUID(example["event_id"]),
        "company_id": UUID(example["company_id"]),
        "correlation_id": UUID(example["correlation_id"]),
        "ticket_id": UUID(example["payload"]["ticket_id"]),
    }


def example_metrics(example: dict) -> SLAResult:
    payload = example["payload"]
    return SLAResult(
        frt=TimerResult(datetime.fromisoformat(payload["frt_deadline"]), 7.52, 0, False),
        ttr=TimerResult(datetime.fromisoformat(payload["ttr_deadline"]), None, 70, False),
        status=SLAStatus.OK,
    )


def test_metrics_updated_matches_repository_contract(metrics_example: dict) -> None:
    calculated_at = datetime.fromisoformat(metrics_example["occurred_at"])
    result = example_metrics(metrics_example)
    event = build_metrics_updated(
        **event_ids(metrics_example), result=result, calculated_at=calculated_at,
    )

    assert event is not None
    assert event.event_type == "sla.metrics_updated"
    assert event.event_id == UUID(metrics_example["event_id"])
    assert json.loads(event.body) == metrics_example


def test_metrics_update_ignores_a_recheck_without_dashboard_changes(metrics_example: dict) -> None:
    result = example_metrics(metrics_example)
    recalculated = replace(result, ttr=replace(result.ttr, remaining_minutes=69))

    assert build_metrics_updated(
        **event_ids(metrics_example), result=recalculated, previous=result,
        calculated_at=datetime.fromisoformat(metrics_example["occurred_at"]) + timedelta(minutes=1),
    ) is None


@pytest.mark.parametrize("change", ["status", "deadline", "minutes", "breach_flag", "closure"])
def test_metrics_update_is_emitted_for_relevant_changes(metrics_example: dict, change: str) -> None:
    previous = example_metrics(metrics_example)
    changes = {
        "status": replace(previous, status=SLAStatus.WARNING),
        "deadline": replace(previous, frt=replace(previous.frt, deadline=previous.frt.deadline + timedelta(minutes=1))),
        "minutes": replace(previous, frt=replace(previous.frt, actual_minutes=8)),
        "breach_flag": replace(previous, frt=replace(previous.frt, breached=True)),
        "closure": previous,
    }
    event = build_metrics_updated(
        **event_ids(metrics_example), result=changes[change], previous=previous,
        ticket_just_closed=change == "closure",
        calculated_at=datetime.fromisoformat(metrics_example["occurred_at"]),
    )

    assert event is not None


def test_breached_event_matches_repository_contract_and_normalizes_timezone() -> None:
    example = json.loads((EXAMPLES / "api_sla_breached.json").read_bytes())
    deadline = datetime.fromisoformat(example["payload"]["deadline_at"])
    offset = timezone(timedelta(hours=3))

    event = build_sla_breached(
        **event_ids(example), metric="frt", deadline_at=deadline.astimezone(offset),
        breached_at=deadline, assigned_operator_id=None, escalation_level="l1",
    )

    assert event.event_type == "sla.breached"
    assert json.loads(event.body) == example


@pytest.fixture
def publisher_broker_url() -> str:
    url = os.environ.get("SLA_TEST_AMQP_URL")
    if not url:
        pytest.skip("SLA_TEST_AMQP_URL must point to a dedicated RabbitMQ test broker")
    return url


@pytest.mark.parametrize("has_route", [True, False])
def test_publisher_reports_unroutable_messages_and_sets_amqp_metadata(
    publisher_broker_url: str, metrics_example: dict, has_route: bool,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")
    event = OutgoingSLAEvent(
        UUID(metrics_example["event_id"]), UUID(metrics_example["correlation_id"]),
        metrics_example["event_type"], json.dumps(metrics_example).encode(),
    )

    async def check() -> None:
        async with asyncio.timeout(10):
            async with await aio_pika.connect_robust(publisher_broker_url) as connection:
                async with connection.channel() as channel:
                    exchange = await channel.declare_exchange("support.events", "topic", durable=True)
                    if not has_route:
                        with pytest.raises(aio_pika.exceptions.DeliveryError):
                            await publish_sla_event(connection, event)
                        return

                    queue = await channel.declare_queue(exclusive=True)
                    await queue.bind(exchange, routing_key="api.sla.#")
                    await publish_sla_event(connection, event)
                    message = await queue.get(timeout=5)
                    assert message.routing_key == "api.sla.metrics_updated"
                    assert message.content_type == "application/json"
                    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
                    assert message.message_id == metrics_example["event_id"]
                    assert message.type == "sla.metrics_updated"
                    assert message.correlation_id == metrics_example["correlation_id"]
                    assert json.loads(message.body) == metrics_example
                    await message.ack()

    asyncio.run(check())


def test_event_rejects_a_naive_timestamp(metrics_example: dict) -> None:
    with pytest.raises(ValueError, match="timezone"):
        build_metrics_updated(
            **event_ids(metrics_example), result=example_metrics(metrics_example),
            calculated_at=datetime(2026, 12, 4, 10, tzinfo=UTC).replace(tzinfo=None),
        )


@pytest.fixture
def publish_database_dsn(monkeypatch: pytest.MonkeyPatch) -> str:
    dsn = os.environ.get("SLA_TEST_DB_DSN")
    if not dsn:
        pytest.skip("SLA_TEST_DB_DSN must point to a PostgreSQL test login")
    monkeypatch.setenv("SLA_DB_DSN", dsn)
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    return dsn


def test_sla_event_is_published_after_database_commit(
    publish_database_dsn: str, publisher_broker_url: str,
    metrics_example: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")
    parameters = {**event_ids(metrics_example), "event_id": uuid4()}
    outgoing = build_metrics_updated(
        **parameters, result=example_metrics(metrics_example),
        calculated_at=datetime.fromisoformat(metrics_example["occurred_at"]),
    )
    assert outgoing is not None
    company_id = parameters["company_id"]

    async def check() -> None:
        engine = create_db_engine(publish_database_dsn)
        try:
            async with asyncio.timeout(10):
                async with await aio_pika.connect_robust(publisher_broker_url) as broker:
                    async with broker.channel() as channel:
                        exchange = await channel.declare_exchange("support.events", "topic", durable=True)
                        queue = await channel.declare_queue(exclusive=True)
                        await queue.bind(exchange, routing_key="api.sla.metrics_updated")

                        async def prepare(database: AsyncConnection) -> list[OutgoingSLAEvent]:
                            await database.execute(text("""
                                INSERT INTO analytics.processed_events (event_id) VALUES (:event_id)
                            """), {"event_id": outgoing.event_id})
                            return [outgoing]

                        async def check_commit_then_publish(connection, event) -> None:
                            async with company_transaction(engine, company_id) as database:
                                assert await database.scalar(text("""
                                    SELECT event_id FROM analytics.processed_events WHERE event_id = :event_id
                                """), {"event_id": outgoing.event_id}) == outgoing.event_id
                            await publish_sla_event(connection, event)

                        monkeypatch.setattr(event_publisher, "publish_sla_event", check_commit_then_publish)
                        await persist_and_publish_sla_events(
                            engine, broker, company_id=company_id, prepare=prepare
                        )
                        message = await queue.get(timeout=5)
                        assert message.message_id == str(outgoing.event_id)
                        await message.ack()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_database_commit_failure_does_not_publish(publish_database_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    publish = AsyncMock()
    monkeypatch.setattr(event_publisher, "publish_sla_event", publish)
    outgoing = OutgoingSLAEvent(uuid4(), uuid4(), "sla.metrics_updated", b"{}")

    async def prepare(database: AsyncConnection) -> list[OutgoingSLAEvent]:
        await database.execute(text("""
            CREATE TEMP TABLE check_commit (id integer UNIQUE DEFERRABLE INITIALLY DEFERRED)
        """))
        await database.execute(text("INSERT INTO check_commit (id) VALUES (1), (1)"))
        return [outgoing]

    async def check() -> None:
        engine = create_db_engine(publish_database_dsn)
        try:
            with pytest.raises(IntegrityError):
                await persist_and_publish_sla_events(engine, Mock(), company_id=uuid4(), prepare=prepare)
            publish.assert_not_called()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_publish_failure_is_reported_without_rolling_back_committed_data(
    publish_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish = AsyncMock(side_effect=ConnectionError("broker unavailable"))
    monkeypatch.setattr(event_publisher, "publish_sla_event", publish)
    outgoing = OutgoingSLAEvent(uuid4(), uuid4(), "sla.metrics_updated", b"{}")
    company_id = uuid4()

    async def prepare(database: AsyncConnection) -> list[OutgoingSLAEvent]:
        await database.execute(text("""
            INSERT INTO analytics.processed_events (event_id) VALUES (:event_id)
        """), {"event_id": outgoing.event_id})
        return [outgoing]

    async def check() -> None:
        engine = create_db_engine(publish_database_dsn)
        broker = Mock()
        try:
            with pytest.raises(ConnectionError, match="broker unavailable"):
                await persist_and_publish_sla_events(
                    engine, broker, company_id=company_id, prepare=prepare
                )
            publish.assert_awaited_once_with(broker, outgoing)
            async with company_transaction(engine, company_id) as database:
                assert await database.scalar(text("""
                    SELECT event_id FROM analytics.processed_events WHERE event_id = :event_id
                """), {"event_id": outgoing.event_id}) == outgoing.event_id
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_outbox_retries_a_failed_publication_with_the_original_event_id(
    publish_database_dsn: str, publisher_broker_url: str, metrics_example: dict,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")
    identifiers = {**event_ids(metrics_example), "event_id": uuid4(), "company_id": uuid4()}
    outgoing = build_metrics_updated(
        **identifiers, result=example_metrics(metrics_example),
        calculated_at=datetime.fromisoformat(metrics_example["occurred_at"]),
    )
    assert outgoing is not None
    company_id = identifiers["company_id"]

    async def prepare(_database: AsyncConnection) -> list[OutgoingSLAEvent]:
        return [outgoing]

    async def check() -> None:
        engine = create_db_engine(publish_database_dsn)
        try:
            async with asyncio.timeout(10):
                async with await aio_pika.connect_robust(publisher_broker_url) as broker:
                    async with broker.channel() as channel:
                        exchange = await channel.declare_exchange("support.events", "topic", durable=True)
                        with pytest.raises(aio_pika.exceptions.DeliveryError):
                            await persist_and_publish_sla_events(
                                engine, broker, company_id=company_id, prepare=prepare
                            )

                        queue = await channel.declare_queue(exclusive=True)
                        await queue.bind(exchange, routing_key="api.sla.metrics_updated")
                        assert not await publish_pending_sla_event(engine, broker, company_id=company_id)
                        assert not await publish_pending_sla_event(
                            engine, broker, company_id=uuid4(), event_id=outgoing.event_id
                        )

                        async with company_transaction(engine, company_id) as database:
                            pending = await database.execute(text("""
                                SELECT attempt_count, published_at FROM analytics.sla_outbox
                                WHERE event_id = :event_id
                            """), {"event_id": outgoing.event_id})
                            assert pending.one() == (1, None)
                            await database.execute(text("""
                                UPDATE analytics.sla_outbox SET available_at = CURRENT_TIMESTAMP
                                WHERE event_id = :event_id
                            """), {"event_id": outgoing.event_id})

                        assert await publish_pending_sla_event(engine, broker, company_id=company_id)
                        delivered = await queue.get(timeout=5)
                        assert delivered.message_id == str(outgoing.event_id)
                        assert delivered.body == outgoing.body
                        await delivered.ack()
                        assert not await publish_pending_sla_event(engine, broker, company_id=company_id)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_outbox_keeps_only_one_notification_for_a_repeated_event(
    publish_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish = AsyncMock()
    monkeypatch.setattr(event_publisher, "publish_sla_event", publish)
    outgoing = OutgoingSLAEvent(uuid4(), uuid4(), "sla.metrics_updated", b"{}")
    company_id = uuid4()

    async def prepare(_database: AsyncConnection) -> list[OutgoingSLAEvent]:
        return [outgoing]

    async def check() -> None:
        engine = create_db_engine(publish_database_dsn)
        broker = Mock()
        try:
            for _ in range(2):
                await persist_and_publish_sla_events(
                    engine, broker, company_id=company_id, prepare=prepare
                )
            assert not await publish_pending_sla_event(engine, broker, company_id=company_id)
            publish.assert_awaited_once_with(broker, outgoing)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_outbox_second_worker_skips_an_event_being_published(
    publish_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    company_id = uuid4()
    outgoing = OutgoingSLAEvent(uuid4(), uuid4(), "sla.metrics_updated", b"{}")

    async def prepare(_database: AsyncConnection) -> list[OutgoingSLAEvent]:
        return [outgoing]

    async def check() -> None:
        engine = create_db_engine(publish_database_dsn)
        broker = Mock()
        publishing = asyncio.Event()
        unblock = asyncio.Event()

        async def hold(_connection, _event) -> None:
            publishing.set()
            await unblock.wait()

        publish = AsyncMock(side_effect=hold)
        monkeypatch.setattr(event_publisher, "publish_sla_event", publish)
        try:
            async with asyncio.timeout(5):
                async with asyncio.TaskGroup() as workers:
                    workers.create_task(persist_and_publish_sla_events(
                        engine, broker, company_id=company_id, prepare=prepare
                    ))
                    try:
                        await publishing.wait()
                        assert not await publish_pending_sla_event(engine, broker, company_id=company_id)
                    finally:
                        unblock.set()
            publish.assert_awaited_once_with(broker, outgoing)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_outbox_worker_continues_other_companies_and_retries_on_next_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_company, second_company = uuid4(), uuid4()
    calls: list[UUID] = []
    second_poll = asyncio.Event()

    async def publish_next(_engine, _broker, *, company_id: UUID) -> bool:
        calls.append(company_id)
        if calls == [first_company]:
            raise ConnectionError("broker unavailable")
        if calls == [first_company, second_company, first_company]:
            second_poll.set()
        return False

    monkeypatch.setattr(event_publisher, "publish_pending_sla_event", publish_next)
    list_companies = AsyncMock(return_value=[first_company, second_company])

    async def check() -> None:
        async with asyncio.timeout(3):
            async with asyncio.TaskGroup() as tasks:
                worker = tasks.create_task(
                    run_sla_outbox(Mock(), Mock(), list_companies, poll_interval=0.01)
                )
                await second_poll.wait()
                worker.cancel()

    asyncio.run(check())

    assert calls[:3] == [first_company, second_company, first_company]


def test_outbox_lifecycle_stops_while_waiting_for_the_next_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        company = uuid4()
        polled = asyncio.Event()
        publish = AsyncMock()

        async def nothing_due(_engine, _broker, *, company_id: UUID) -> bool:
            await publish(company_id)
            polled.set()
            return False

        monkeypatch.setattr(event_publisher, "publish_pending_sla_event", nothing_due)
        async with asyncio.timeout(2):
            async with running_sla_outbox(Mock(), Mock(), AsyncMock(return_value=[company]), poll_interval=60):
                await polled.wait()

        publish.assert_awaited_once_with(company)

    asyncio.run(check())


def test_outbox_lifecycle_finishes_in_progress_publish_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        completed = asyncio.Event()
        publish = AsyncMock()

        async def wait_for_broker(_engine, _broker, *, company_id: UUID) -> bool:
            await publish(company_id)
            started.set()
            await release.wait()
            completed.set()
            return True

        async def finish_publish() -> None:
            release.set()

        monkeypatch.setattr(event_publisher, "publish_pending_sla_event", wait_for_broker)
        company = uuid4()
        async with asyncio.timeout(2):
            async with running_sla_outbox(Mock(), Mock(), AsyncMock(return_value=[company])):
                await started.wait()
                finisher = asyncio.create_task(finish_publish())
            await finisher

        assert completed.is_set()
        publish.assert_awaited_once_with(company)

    asyncio.run(check())


def test_outbox_lifecycle_cancels_worker_after_shutdown_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def stalled_publish(_engine, _broker, *, company_id: UUID) -> bool:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(event_publisher, "publish_pending_sla_event", stalled_publish)
        async with asyncio.timeout(2):
            async with running_sla_outbox(
                Mock(), Mock(), AsyncMock(return_value=[uuid4()]), shutdown_timeout=0.01,
            ):
                await started.wait()

        assert cancelled.is_set()

    asyncio.run(check())
