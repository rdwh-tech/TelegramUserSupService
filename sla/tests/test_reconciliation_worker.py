import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
import test_reconciliation
from fastapi.testclient import TestClient
from pydantic import SecretStr

import main
import reconciliation_worker
from database import create_db_engine
from reconciliation_worker import list_reconciliation_companies, running_reconciliation

database_dsn = test_reconciliation.database_dsn


def test_reconciliation_discovers_companies_that_have_source_tickets(database_dsn: str) -> None:
    async def check() -> None:
        engine = create_db_engine(database_dsn)
        try:
            companies = await list_reconciliation_companies(engine)
            assert {UUID(int=2), UUID(int=100), UUID(int=900)} <= set(companies)
            assert UUID(int=3) not in companies
            assert len(companies) == len(set(companies))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_reconciliation_runs_immediately_and_repeats_after_company_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        engine = Mock()
        companies = [UUID(int=100), UUID(int=200)]
        starts: list[tuple[UUID, datetime]] = []
        completed = asyncio.Event()
        discover = AsyncMock(return_value=companies)

        async def reconcile(db, *, company_id, through, page_size):
            assert db is engine
            assert through.tzinfo is UTC
            assert page_size > 0
            starts.append((company_id, through))
            if len(starts) == 1:
                raise RuntimeError("company temporarily unavailable")
            if len(starts) == 4:
                completed.set()

        monkeypatch.setattr(reconciliation_worker, "list_reconciliation_companies", discover)
        monkeypatch.setattr(reconciliation_worker, "reconcile_company_ticket_state", reconcile, raising=False)
        async with running_reconciliation(engine, interval_seconds=0.01):
            await asyncio.wait_for(completed.wait(), timeout=1)

        assert [company for company, _ in starts] == companies * 2
        assert starts[0][1] == starts[1][1]
        assert starts[2][1] == starts[3][1] and starts[2][1] > starts[0][1]
        assert discover.await_count == 2

    asyncio.run(check())


@pytest.mark.parametrize("enabled", [False, True])
def test_fastapi_starts_and_stops_reconciliation_with_background_workers(
    monkeypatch: pytest.MonkeyPatch, enabled: bool,
) -> None:
    calls: list[str] = []
    broker = Mock(channel=AsyncMock())
    engine = Mock()
    engine.dispose = AsyncMock()

    @asynccontextmanager
    async def broker_connection(url):
        yield broker

    @asynccontextmanager
    async def deadline_workers(db, amqp):
        calls.append("deadline start")
        yield
        calls.append("deadline stop")

    @asynccontextmanager
    async def reconciliation(db, *, interval_seconds):
        assert db is engine
        assert interval_seconds == 600
        calls.append("reconciliation start")
        yield
        calls.append("reconciliation stop")

    @asynccontextmanager
    async def consumer(db, amqp, *, prefetch_count):
        yield Mock()

    monkeypatch.delenv("SLA_RECONCILE_INTERVAL_SECONDS", raising=False)
    monkeypatch.setattr(main, "create_db_engine", lambda _: engine)
    monkeypatch.setattr(main, "rabbitmq_connection", broker_connection)
    monkeypatch.setattr(main, "declare_analytics_topology", AsyncMock())
    monkeypatch.setattr(main, "running_sla_workers", deadline_workers)
    monkeypatch.setattr(main, "running_reconciliation", reconciliation, raising=False)
    monkeypatch.setattr(main, "running_event_consumer", consumer)
    settings = main.Settings(
        db_dsn=SecretStr("postgresql://test@localhost/test"),
        amqp_url=SecretStr("amqp://test@localhost/"),
        background_enabled=enabled,
    )
    with TestClient(main.create_app(settings)) as client:
        assert client.get("/health").status_code == 200
        assert calls == (["deadline start", "reconciliation start"] if enabled else [])

    assert calls == (
        ["deadline start", "reconciliation start", "reconciliation stop", "deadline stop"]
        if enabled else []
    )
