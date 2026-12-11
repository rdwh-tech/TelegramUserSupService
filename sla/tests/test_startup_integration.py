from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import SecretStr
from test_session_client import COMPANY_ID, TOKEN, payload

import main


def test_session_cache_and_all_workers_share_the_app_lifespan(monkeypatch: pytest.MonkeyPatch) -> None:
    lifecycle: list[str] = []
    session_requests: list[str] = []
    engine = Mock(dispose=AsyncMock())
    broker = Mock(channel=AsyncMock())

    def worker(name: str):
        @asynccontextmanager
        async def running(*args, **kwargs):
            lifecycle.append(f"{name} start")
            yield Mock()
            lifecycle.append(f"{name} stop")

        return running

    @asynccontextmanager
    async def connect(url: str):
        yield broker

    def authenticate(request: httpx.Request) -> httpx.Response:
        session_requests.append(request.url.path)
        return httpx.Response(200, json=payload())

    def make_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(authenticate), **kwargs)

    monkeypatch.setattr(main, "create_db_engine", lambda _: engine)
    monkeypatch.setattr(main, "rabbitmq_connection", connect)
    monkeypatch.setattr(main, "declare_analytics_topology", AsyncMock())
    monkeypatch.setattr(main, "running_sla_workers", worker("deadlines"))
    monkeypatch.setattr(main, "running_reconciliation", worker("reconciliation"))
    monkeypatch.setattr(main, "running_event_consumer", worker("consumer"))
    monkeypatch.setattr(main, "AsyncClient", make_client)
    monkeypatch.setenv("SLA_API_BASE_URL", "http://main-api:8080")
    monkeypatch.setenv("SLA_AUTH_CACHE_TTL", "15s")

    app = main.create_app(main.Settings(
        db_dsn=SecretStr("postgresql://test@localhost/test"),
        amqp_url=SecretStr("amqp://test@localhost/"),
        background_enabled=True,
    ))

    @app.get("/analytics/v1/lifespan-check")
    async def identity(request: Request) -> dict[str, str]:
        return {"company": str(request.state.company_id)}

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert lifecycle == ["deadlines start", "reconciliation start", "consumer start"]
        for _ in range(2):
            response = client.get("/analytics/v1/lifespan-check", headers={"Authorization": f"Bearer {TOKEN}"})
            assert response.status_code == 200
            assert response.json() == {"company": str(COMPANY_ID)}
        assert session_requests == ["/internal/auth/v1/session"]

    assert lifecycle == [
        "deadlines start", "reconciliation start", "consumer start",
        "consumer stop", "reconciliation stop", "deadlines stop",
    ]
