import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import test_database
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

import background_workers
import main
from background_workers import list_companies_with_background_work, running_sla_workers
from database import analytics_transaction, company_transaction, create_db_engine
from main import Settings, create_app
from test_database import insert_ticket_state

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn


def test_background_role_finds_only_companies_with_work(migrated_database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(migrated_database_dsn)
        due_company, future_company, outbox_company, published_company = (uuid4() for _ in range(4))
        now = datetime.now(UTC)
        try:
            async with company_transaction(engine, due_company) as connection:
                await insert_ticket_state(connection, due_company, now, now - timedelta(minutes=1))
            async with company_transaction(engine, future_company) as connection:
                await insert_ticket_state(connection, future_company, now, now + timedelta(hours=1))
            for company, published in [(outbox_company, None), (published_company, now)]:
                async with company_transaction(engine, company) as connection:
                    await connection.execute(text("""
                        INSERT INTO analytics.sla_outbox (
                            company_id, event_id, correlation_id, event_type, body,
                            available_at, published_at
                        ) VALUES (:company_id, :event_id, :correlation_id, 'sla.breached',
                                  :body, :available_at, :published_at)
                    """), {
                        "company_id": company, "event_id": uuid4(), "correlation_id": uuid4(),
                        "body": b"{}", "available_at": now - timedelta(minutes=1),
                        "published_at": published,
                    })
            companies = await list_companies_with_background_work(engine)
            assert {due_company, outbox_company} <= set(companies)
            assert len(companies) == len(set(companies))
            assert future_company not in companies
            assert published_company not in companies

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(text("SELECT current_user")) == "analytics_svc"
                assert await connection.scalar(text("""
                    SELECT count(*) FROM analytics.ticket_state WHERE company_id = :company_id
                """), {"company_id": due_company}) == 0
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_workers_run_a_batch_for_each_company_and_stop_before_outbox_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        engine, broker = Mock(), Mock()
        companies = [uuid4(), uuid4(), uuid4()]
        now = datetime.now(UTC)
        calls = []
        first_pass = asyncio.Event()
        discover = AsyncMock(return_value=companies)
        batch = AsyncMock(side_effect=[0, RuntimeError("batch failed"), 0])

        async def scheduler(run_sweep, stop):
            await run_sweep(now)
            first_pass.set()
            await stop.wait()
            calls.append("scheduler stopped")

        @asynccontextmanager
        async def outbox(db, amqp, list_companies):
            assert db is engine and amqp is broker
            assert await list_companies() == companies
            calls.append("outbox opened")
            yield
            calls.append("outbox stopped")

        monkeypatch.setattr(
            background_workers, "list_companies_with_background_work", discover,
        )
        monkeypatch.setattr(background_workers, "run_deadline_scheduler", scheduler, raising=False)
        monkeypatch.setattr(background_workers, "running_sla_outbox", outbox, raising=False)
        monkeypatch.setattr(background_workers, "process_due_batch", batch, raising=False)
        async with running_sla_workers(engine, broker):
            await asyncio.wait_for(first_pass.wait(), timeout=1)
        assert calls == ["outbox opened", "scheduler stopped", "outbox stopped"]
        assert [call.kwargs["company_id"] for call in batch.await_args_list] == companies
        assert all(call.kwargs["now"] == now for call in batch.await_args_list)

    asyncio.run(check())


@pytest.mark.parametrize("enabled", [True, False])
def test_fastapi_starts_workers_only_when_enabled(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    calls = []
    engine = Mock()
    channel = Mock()
    broker = Mock(channel=AsyncMock(return_value=channel))

    async def dispose() -> None:
        calls.append("database stopped")

    @asynccontextmanager
    async def broker_connection(url):
        yield broker
        calls.append("broker stopped")

    @asynccontextmanager
    async def workers(db, amqp):
        assert db is engine and amqp is broker
        calls.append("workers started")
        yield
        calls.append("workers stopped")

    @asynccontextmanager
    async def consumer(db, amqp, *, prefetch_count):
        yield Mock()

    engine.dispose = dispose
    monkeypatch.setenv("SLA_BACKGROUND_ENABLED", str(enabled).lower())
    monkeypatch.setattr(main, "create_db_engine", lambda _: engine)
    monkeypatch.setattr(main, "rabbitmq_connection", broker_connection)
    monkeypatch.setattr(main, "declare_analytics_topology", AsyncMock())
    monkeypatch.setattr(main, "running_sla_workers", workers, raising=False)
    monkeypatch.setattr(main, "running_event_consumer", consumer, raising=False)
    app = create_app(Settings(
        db_dsn=SecretStr("postgresql://test@localhost/test"),
        amqp_url=SecretStr("amqp://test@localhost/"),
    ))
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert calls == (["workers started"] if enabled else [])

    assert calls == (
        ["workers started", "workers stopped", "broker stopped", "database stopped"]
        if enabled else ["broker stopped", "database stopped"]
    )
