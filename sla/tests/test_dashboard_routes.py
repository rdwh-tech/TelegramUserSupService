from contextlib import asynccontextmanager
from uuid import UUID

import pytest
import test_database
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from dashboard_routes import router
from database import create_db_engine

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

PREFIX = "/analytics/v1"
REQUEST_ID = UUID("5979691d-f67a-4c85-92de-203fcb4a94bc")
PERIOD = {"from": "2026-12-08T09:00:00Z", "to": "2026-12-08T12:00:00Z"}


def build_test_app(
    *, dsn: str | None = None, company_id: UUID | None = None,
    role: str | None = None, max_period_days: int = 366,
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

    # Stand in for the middleware that supplies a verified session from PR #66.
    @app.middleware("http")
    async def put_verified_session(request: Request, call_next):
        request.state.request_id = REQUEST_ID
        if company_id is not None:
            request.state.company_id = company_id
            request.state.role = role
        return await call_next(request)

    app.include_router(router)
    return app


@pytest.mark.parametrize("route", ["/overview", "/timeseries", "/csat"])
@pytest.mark.parametrize(
    ("company_id", "role", "status", "code"),
    [
        (None, None, 401, "UNAUTHORIZED"),
        (UUID(int=1200), "operator_l1", 403, "ACCESS_DENIED"),
        (UUID(int=1200), "operator_l2", 403, "ACCESS_DENIED"),
    ],
)
def test_dashboard_routes_require_verified_admin_context(
    route: str, company_id: UUID | None, role: str | None, status: int, code: str,
) -> None:
    with TestClient(build_test_app(company_id=company_id, role=role)) as client:
        response = client.get(
            PREFIX + route, headers={"X-Company-Id": str(UUID(int=1200))},
            params={**PERIOD, "company_id": str(UUID(int=1200))},
        )
    assert response.status_code == status
    assert response.headers["X-Request-Id"] == str(REQUEST_ID)
    if status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize(
    ("route", "params", "expected_fields"),
    [
        ("/overview", {**PERIOD, "to": "2026-12-01T10:00:00Z"}, {"to"}),
        ("/timeseries", {**PERIOD, "granularity": "week"}, {"metric"}),
        ("/csat", {"from": "invalid"}, {"from", "to"}),
        ("/overview", {**PERIOD, "to": "2026-12-09T12:00:00Z"}, {"to"}),
    ],
)
def test_dashboard_routes_return_validation_error_before_querying_database(
    route: str, params: dict[str, str], expected_fields: set[str],
) -> None:
    with TestClient(build_test_app(company_id=UUID(int=1200), role="admin", max_period_days=1)) as client:
        response = client.get(PREFIX + route, params=params)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["request_id"] == str(REQUEST_ID)
    assert set(error["details"]["fields"]) == expected_fields


def test_dashboard_reports_unavailable_database_for_an_admin() -> None:
    with TestClient(build_test_app(company_id=UUID(int=1200), role="admin")) as client:
        response = client.get(PREFIX + "/overview", params=PERIOD)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_overview_returns_numeric_json_and_does_not_accept_company_from_request(
    migrated_database_dsn: str,
) -> None:
    with TestClient(build_test_app(dsn=migrated_database_dsn, company_id=UUID(int=1200), role="admin")) as client:
        response = client.get(
            PREFIX + "/overview",
            params={**PERIOD, "from": "2026-12-08T12:00:00+03:00", "company_id": str(UUID(int=1300))},
            headers={"X-Company-Id": str(UUID(int=1300))},
        )
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == str(REQUEST_ID)
    result = response.json()
    assert result["period"] == PERIOD
    assert result["metrics"]["total_tickets"] == 4
    assert result["metrics"]["avg_first_response_minutes"] == 8
    assert result["metrics"]["csat"] == {"average": None, "positive_percent": None, "rated_count": 0}
    assert result["dynamics"]["tickets_count"] is None


def test_timeseries_returns_sorted_utc_points_including_gaps(database_dsn: str) -> None:
    with TestClient(build_test_app(dsn=database_dsn, company_id=UUID(int=1500), role="admin")) as client:
        response = client.get(PREFIX + "/timeseries", params={
            "from": "2026-12-08T00:00:00Z", "to": "2026-12-09T12:00:00Z",
            "metric": "avg_first_response_minutes", "granularity": "day",
        })
    assert response.status_code == 200
    assert response.json() == {
        "metric": "avg_first_response_minutes",
        "granularity": "day",
        "points": [
            {"bucket_start": "2026-12-08T00:00:00Z", "value": None, "count": 0},
            {"bucket_start": "2026-12-09T00:00:00Z", "value": 10, "count": 2},
        ],
    }


def test_csat_serializes_scores_as_numbers_and_distinguishes_unrated_tickets(database_dsn: str) -> None:
    with TestClient(build_test_app(dsn=database_dsn, company_id=UUID(int=1400), role="admin")) as client:
        response = client.get(PREFIX + "/csat", params=PERIOD)
    assert response.status_code == 200
    result = response.json()
    assert result["average"] == 3.67
    assert result["positive_percent"] == 66.7
    assert result["rated_count"] == 3
    assert result["unrated_count"] == 1
    assert result["distribution"][1] == {"score": 2, "count": 1, "share": 0.3333}
