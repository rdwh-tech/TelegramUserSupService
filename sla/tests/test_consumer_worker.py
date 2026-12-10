import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
import test_database
from aio_pika import Message
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from test_event_dispatch import example

import consumer_worker
import main
from broker import ANALYTICS_QUEUE, EVENTS_EXCHANGE, rabbitmq_connection
from consumer_worker import running_event_consumer
from database import company_transaction
from event_dispatch import decode_sla_event
from main import Settings, create_app

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

TEST_DATABASE = SecretStr("postgresql://test@localhost/test")
TEST_BROKER = SecretStr("amqp://test@localhost/")


def test_worker_uses_the_production_queue_and_waits_for_current_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        engine, broker = Mock(), Mock()
        active = asyncio.Event()
        stopping = asyncio.Event()
        finish = asyncio.Event()
        finished = asyncio.Event()

        async def consume(*args, **kwargs) -> None:
            active.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                stopping.set()
                await finish.wait()
                finished.set()
                raise

        handler = AsyncMock(side_effect=consume)
        monkeypatch.setattr(consumer_worker, "consume_events", handler, raising=False)

        async def release() -> None:
            await stopping.wait()
            assert not finished.is_set()
            finish.set()

        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            async with running_event_consumer(engine, broker, prefetch_count=17) as task:
                await active.wait()
                assert not task.done()
                group.create_task(release())

        assert finished.is_set()
        assert task.cancelled()
        handler.assert_awaited_once_with(broker, ANALYTICS_QUEUE, engine, decode_sla_event, prefetch_count=17)

    asyncio.run(check())


def test_worker_cancels_stalled_delivery_after_shutdown_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def consume(*args, **kwargs) -> None:
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
                raise

        monkeypatch.setattr(consumer_worker, "consume_events", consume, raising=False)
        async with asyncio.timeout(2):
            async with running_event_consumer(Mock(), Mock(), prefetch_count=10, shutdown_timeout=0.01) as task:
                await started.wait()
        assert cancelled.is_set()
        assert task.cancelled()

    asyncio.run(check())


@pytest.mark.parametrize(("has_db", "has_broker"), [(True, True), (True, False), (False, True), (False, False)])
def test_fastapi_starts_consumer_only_with_both_dependencies(
    monkeypatch: pytest.MonkeyPatch, has_db: bool, has_broker: bool,
) -> None:
    calls: list[str] = []
    engine = Mock()
    channel = Mock()
    broker = Mock(channel=AsyncMock(return_value=channel))

    async def dispose() -> None:
        calls.append("database stopped")

    @asynccontextmanager
    async def connect(url):
        yield broker
        calls.append("broker stopped")

    @asynccontextmanager
    async def worker(db, amqp, *, prefetch_count):
        assert db is engine and amqp is broker
        assert prefetch_count == 17
        calls.append("consumer started")
        yield Mock()
        calls.append("consumer stopped")

    engine.dispose = dispose
    monkeypatch.setenv("SLA_EVENTS_PREFETCH", "17")
    monkeypatch.setattr(main, "create_db_engine", lambda _: engine)
    monkeypatch.setattr(main, "rabbitmq_connection", connect)
    monkeypatch.setattr(main, "declare_analytics_topology", AsyncMock())
    monkeypatch.setattr(main, "running_event_consumer", worker, raising=False)
    settings = Settings(
        db_dsn=TEST_DATABASE if has_db else None, amqp_url=TEST_BROKER if has_broker else None,
    )

    with TestClient(create_app(settings)) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert calls == (["consumer started"] if has_db and has_broker else [])
    expected = ["consumer started", "consumer stopped"] if has_db and has_broker else []
    if has_broker:
        expected.append("broker stopped")
    if has_db:
        expected.append("database stopped")
    assert calls == expected


def test_readiness_reports_stopped_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = Mock(channel=AsyncMock(return_value=Mock(ready=AsyncMock(), is_closed=False)))
    engine = Mock(dispose=AsyncMock())
    connection = Mock(execute=AsyncMock())

    @asynccontextmanager
    async def connect(url):
        yield broker

    @asynccontextmanager
    async def transaction(db):
        yield connection

    @asynccontextmanager
    async def stopped_worker(db, amqp, *, prefetch_count):
        yield Mock(done=Mock(return_value=True))

    monkeypatch.setattr(main, "create_db_engine", lambda _: engine)
    monkeypatch.setattr(main, "rabbitmq_connection", connect)
    monkeypatch.setattr(main, "declare_analytics_topology", AsyncMock())
    monkeypatch.setattr(main, "analytics_transaction", transaction)
    monkeypatch.setattr(main, "running_event_consumer", stopped_worker, raising=False)

    with TestClient(create_app(Settings(db_dsn=TEST_DATABASE, amqp_url=TEST_BROKER))) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 503


def test_app_consumes_ticket_created_and_commits_it_to_postgres(
    migrated_database_dsn: str, broker_url: str,
) -> None:
    async def check() -> None:
        event = example("ticket_created")
        event_id, ticket_id = uuid4(), uuid4()
        event["event_id"] = str(event_id)
        event["payload"]["ticket_id"] = str(ticket_id)
        company_id = UUID(event["company_id"])
        app = create_app(Settings(
            db_dsn=SecretStr(migrated_database_dsn), amqp_url=SecretStr(broker_url),
        ))

        async with app.router.lifespan_context(app) as state:
            async with rabbitmq_connection(broker_url) as connection:
                channel = await connection.channel()
                exchange = await channel.get_exchange(EVENTS_EXCHANGE)
                await exchange.publish(Message(json.dumps(event).encode()), routing_key="analytics.ticket.created")
                async with asyncio.timeout(4):
                    while True:
                        async with company_transaction(state["db_engine"], company_id) as database:
                            processed = await database.scalar(text("""
                                SELECT event_id FROM analytics.processed_events WHERE event_id = :event_id
                            """), {"event_id": event_id})
                            if processed == event_id:
                                assert await database.scalar(text("""
                                    SELECT status FROM analytics.ticket_state WHERE ticket_id = :ticket_id
                                """), {"ticket_id": ticket_id}) == event["payload"]["status"]
                                break
                        await asyncio.sleep(0.05)

    asyncio.run(check())
