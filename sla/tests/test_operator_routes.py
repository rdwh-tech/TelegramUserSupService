from contextlib import asynccontextmanager
from uuid import UUID

import pytest
import test_database
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from database import create_db_engine
from operator_routes import router

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

PREFIX = "/analytics/v1/operators"
COMPANY = UUID(int=2100)
L1 = UUID(int=2101)
L2 = UUID(int=2102)
FOREIGN = UUID(int=2201)
REQUEST_ID = UUID("5979691d-f67a-4c85-92de-203fcb4a94bc")
PERIOD = {"from": "2026-12-08T09:00:00Z", "to": "2026-12-08T12:00:00Z"}


def app_with_test_session(
    *, dsn: str | None = None, role: str | None = "admin", max_period_days: int = 366, company: UUID = COMPANY,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        engine = create_db_engine(dsn) if dsn else None
        try:
            yield {"db_engine": engine, "max_dashboard_period_days": max_period_days}
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(lifespan=lifespan)

    # Substitute a verified session from the authentication middleware.
    @app.middleware("http")
    async def test_session(request: Request, call_next):
        request.state.request_id = REQUEST_ID
        if role is not None:
            request.state.company_id = company
            request.state.role = role
        return await call_next(request)

    app.include_router(router)
    return app


@pytest.mark.parametrize("route", ["/stats", f"/{L1}/stats"])
@pytest.mark.parametrize(("role", "status", "code"), [
    (None, 401, "UNAUTHORIZED"), ("operator_l1", 403, "ACCESS_DENIED"),
    ("operator_l2", 403, "ACCESS_DENIED"),
])
def test_operator_stats_requires_an_admin(route: str, role: str | None, status: int, code: str) -> None:
    with TestClient(app_with_test_session(role=role)) as client:
        response = client.get(PREFIX + route, params=PERIOD)
    assert response.status_code == status
    assert response.headers["X-Request-Id"] == str(REQUEST_ID)
    assert response.json()["error"]["code"] == code
    if status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(("route", "query", "fields"), [
    ("/stats", {}, {"from", "to"}),
    ("/stats", {**PERIOD, "from": "2026-12-08T09:00:00"}, {"from"}),
    ("/stats", {**PERIOD, "to": "2026-12-08T08:00:00Z"}, {"to"}),
    ("/stats", {**PERIOD, "to": "2026-12-10T12:00:00Z"}, {"to"}),
    ("/invalid/stats", PERIOD, {"operator_id"}),
])
def test_operator_stats_validates_filters_before_touching_database(
    route: str, query: dict[str, str], fields: set[str],
) -> None:
    with TestClient(app_with_test_session(max_period_days=1)) as client:
        response = client.get(PREFIX + route, params=query)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert set(error["details"]["fields"]) == fields


def test_operator_list_uses_company_from_session_and_returns_numeric_metrics(migrated_database_dsn: str) -> None:
    with TestClient(app_with_test_session(dsn=migrated_database_dsn)) as client:
        response = client.get(
            PREFIX + "/stats", params={**PERIOD, "company_id": str(UUID(int=2200))},
            headers={"X-Company-Id": str(UUID(int=2200))},
        )
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == str(REQUEST_ID)
    assert response.json() == {"items": [
        {"operator_id": str(L1), "closed_tickets": 2, "avg_first_response_minutes": 8,
         "sla_compliance_percent": 33.3, "csat": None},
        {"operator_id": str(L2), "closed_tickets": 0, "avg_first_response_minutes": None,
         "sla_compliance_percent": None, "csat": None},
    ]}


def test_operator_detail_distinguishes_empty_stats_from_missing_operator(migrated_database_dsn: str) -> None:
    with TestClient(app_with_test_session(dsn=migrated_database_dsn)) as client:
        empty = client.get(f"{PREFIX}/{L2}/stats", params=PERIOD)
        foreign = client.get(f"{PREFIX}/{FOREIGN}/stats", params=PERIOD)
        unknown = client.get(f"{PREFIX}/{UUID(int=999)}/stats", params=PERIOD)
    assert empty.status_code == 200
    assert empty.json() == {
        "operator_id": str(L2), "closed_tickets": 0, "avg_first_response_minutes": None,
        "sla_compliance_percent": None, "csat": None,
    }
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json()
    assert foreign.json()["error"]["code"] == "NOT_FOUND"


def test_operator_stats_reports_unconfigured_database() -> None:
    with TestClient(app_with_test_session()) as client:
        response = client.get(PREFIX + "/stats", params=PERIOD)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
