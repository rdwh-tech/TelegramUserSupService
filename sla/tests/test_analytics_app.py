import asyncio
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
import test_database
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from test_deadline_processing import START, seed_ticket
from test_session_client import REQUEST_ID, TOKEN, payload

import main
from database import company_transaction, create_db_engine

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

PREFIX = "/analytics/v1"
PERIOD = {"from": "2026-12-08T09:00:00Z", "to": "2026-12-08T12:00:00Z"}
HEADERS = {"Authorization": f"Bearer {TOKEN}", "X-Request-Id": str(REQUEST_ID)}
SAVED_TICKET = UUID(int=6301)
FOREIGN_TICKET = UUID(int=3003)
OPERATOR = UUID(int=2101)
FOREIGN_OPERATOR = UUID(int=2201)


def authenticated_app(
    monkeypatch: pytest.MonkeyPatch, dsn: str, *, company_id: UUID, role: str = "admin",
) -> FastAPI:
    def authenticate(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/auth/v1/session"
        assert request.headers["Authorization"] == HEADERS["Authorization"]
        return httpx.Response(200, json=payload(company_id=str(company_id), role=role))

    def make_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(authenticate), **kwargs)

    monkeypatch.setattr(main, "AsyncClient", make_client)
    monkeypatch.setenv("SLA_API_BASE_URL", "http://main-api:8080")
    return main.create_app(main.Settings(db_dsn=SecretStr(dsn), amqp_url=None, background_enabled=False))


@pytest.mark.parametrize(
    ("route", "company", "extra_params", "fields", "expected"),
    [
        ("/overview", 1200, {}, ("metrics", "total_tickets"), 4),
        ("/timeseries", 1200, {"metric": "avg_first_response_minutes", "granularity": "day"},
         ("points", 0, "value"), 8),
        ("/csat", 1400, {}, ("rated_count",), 3),
        ("/operators/stats", 2100, {}, ("items", 0, "operator_id"), str(OPERATOR)),
        (f"/operators/{OPERATOR}/stats", 2100, {}, ("closed_tickets",), 2),
    ],
)
def test_admin_can_use_b1_through_b5_in_the_real_app(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch, route: str, company: int,
    extra_params: dict, fields: tuple, expected: object,
) -> None:
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=UUID(int=company))
    with TestClient(app) as client:
        response = client.get(
            PREFIX + route, params={**PERIOD, **extra_params, "company_id": str(UUID(int=2200))},
            headers={**HEADERS, "X-Company-Id": str(UUID(int=2200))},
        )
        assert response.status_code == 200
        assert response.headers["X-Request-Id"] == str(REQUEST_ID)
        result = response.json()
        for field in fields:
            result = result[field]
        assert result == expected


@pytest.mark.parametrize("role", ["operator_l1", "operator_l2"])
def test_operator_cannot_use_admin_analytics_in_the_real_app(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch, role: str,
) -> None:
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=UUID(int=2100), role=role)
    with TestClient(app) as client:
        for route in ("/overview", "/timeseries", "/csat", "/operators/stats", f"/operators/{OPERATOR}/stats"):
            response = client.get(PREFIX + route, headers=HEADERS, params=PERIOD)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "ACCESS_DENIED"


def test_admin_cannot_read_the_stats_of_another_company_operator(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=UUID(int=2100))
    with TestClient(app) as client:
        response = client.get(PREFIX + f"/operators/{FOREIGN_OPERATOR}/stats", headers=HEADERS, params=PERIOD)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


def test_operator_can_read_own_ticket_sla_via_single_and_batch_routes(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    company = UUID(int=1)

    async def seed_saved_ticket() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, company) as connection:
                await seed_ticket(connection, SAVED_TICKET, first_response_at=START + timedelta(minutes=3))
        finally:
            await engine.dispose()

    asyncio.run(seed_saved_ticket())
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=company, role="operator_l1")
    ticket_path = PREFIX + f"/tickets/{SAVED_TICKET}/sla"
    batch_path = PREFIX + "/tickets/sla-batch"
    with TestClient(app) as client:
        assert client.get(ticket_path).status_code == 401
        single = client.get(ticket_path, headers=HEADERS)
        assert single.status_code == 200
        assert single.json()["frt"]["actual_minutes"] == 3

        foreign = client.get(PREFIX + f"/tickets/{FOREIGN_TICKET}/sla", headers=HEADERS)
        assert foreign.status_code == 404
        assert foreign.json()["error"]["code"] == "TICKET_NOT_FOUND"

        batch = client.post(batch_path, json={"ticket_ids": [str(FOREIGN_TICKET), str(SAVED_TICKET)]}, headers=HEADERS)
        assert batch.status_code == 200
        assert [item["ticket_id"] for item in batch.json()["items"]] == [str(SAVED_TICKET)]
        assert batch.json()["not_found"] == [str(FOREIGN_TICKET)]
