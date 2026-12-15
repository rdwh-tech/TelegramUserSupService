from uuid import UUID

import httpx
import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

import main
from main import Settings, create_app
from test_session_client import COMPANY_ID, REQUEST_ID, TOKEN, payload

PREFIX = "/analytics/v1"
TICKET_ID = "00000000-0000-0000-0000-000000000001"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "X-Request-Id": str(REQUEST_ID)}
ADMIN_ROUTES = [
    ("GET", "/overview"),
    ("GET", "/timeseries"),
    ("GET", "/csat"),
    ("GET", "/operators/stats"),
    ("GET", f"/operators/{TICKET_ID}/stats"),
]
TICKET_ROUTES = [("GET", f"/tickets/{TICKET_ID}/sla"), ("POST", "/tickets/sla-batch")]


def build_test_app(monkeypatch, respond, *, configured=True):
    def make_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(main, "AsyncClient", make_client, raising=False)
    # These synthetic endpoints observe the request state produced by the middleware.
    for name in ("dashboard_router", "operator_router", "ticket_sla_router"):
        monkeypatch.setattr(main, name, APIRouter())
    monkeypatch.delenv("API_BASE_URL", raising=False)
    if configured:
        monkeypatch.setenv("SLA_API_BASE_URL", "http://main-api")
    else:
        monkeypatch.delenv("SLA_API_BASE_URL", raising=False)
    app = create_app(Settings())

    async def identity(request: Request):
        return {
            "company_id": getattr(request.state, "company_id", None),
            "role": getattr(request.state, "role", None),
            "request_id": getattr(request.state, "request_id", None),
        }

    for method, route in ADMIN_ROUTES + TICKET_ROUTES:
        app.add_api_route(PREFIX + route, identity, methods=[method])
    app.add_api_route(f"{PREFIX}/other", identity, methods=["GET"])
    return app


@pytest.mark.parametrize("role", ["admin", "operator_l1", "operator_l2"])
@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES + TICKET_ROUTES)
def test_analytics_routes_enforce_roles_and_use_company_from_api(
    monkeypatch: pytest.MonkeyPatch, role: str, method: str, path: str,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == HEADERS["Authorization"]
        assert request.headers["X-Request-Id"] == str(REQUEST_ID)
        return httpx.Response(200, json=payload(role=role))

    with TestClient(build_test_app(monkeypatch, respond)) as client:
        response = client.request(
            method, PREFIX + path,
            headers={**HEADERS, "X-Company-Id": TICKET_ID},
            params={"company_id": TICKET_ID},
        )
    assert response.headers.get("X-Request-Id") == str(REQUEST_ID)
    if role == "admin" or (method, path) in TICKET_ROUTES:
        assert response.status_code == 200
        assert response.json() == {
            "company_id": str(COMPANY_ID), "role": role, "request_id": str(REQUEST_ID),
        }
    else:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "ACCESS_DENIED"


@pytest.mark.parametrize("authorization", ["", "Basic abc", "Bearer", "Bearer one two", "Bearer one,two"])
def test_invalid_bearer_is_rejected_without_calling_api(
    monkeypatch: pytest.MonkeyPatch, authorization: str,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        pytest.fail("The main API must not be called for a malformed Authorization header")

    with TestClient(build_test_app(monkeypatch, respond)) as client:
        response = client.get(PREFIX + "/overview", headers={"Authorization": authorization})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    request_id = response.headers["X-Request-Id"]
    assert str(UUID(request_id)) == request_id
    assert response.json()["error"]["request_id"] == request_id
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_rejects_duplicate_authorization_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        pytest.fail("Multiple bearer headers make the token ambiguous")

    headers = [("Authorization", "Bearer one"), ("Authorization", "Bearer two")]
    with TestClient(build_test_app(monkeypatch, respond)) as client:
        response = client.get(PREFIX + "/overview", headers=headers)
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("upstream", "status", "code", "attempts"),
    [
        (401, 401, "UNAUTHORIZED", 1),
        (403, 403, "ACCESS_DENIED", 1),
        (503, 503, "SERVICE_UNAVAILABLE", 2),
    ],
)
def test_analytics_returns_contract_errors_and_retries_only_transient_responses(
    monkeypatch: pytest.MonkeyPatch, upstream: int, status: int, code: str, attempts: int,
) -> None:
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(upstream, json={"error": {"message": "upstream internal details"}})

    with TestClient(build_test_app(monkeypatch, respond)) as client:
        response = client.get(PREFIX + "/overview", headers=HEADERS)

    assert response.status_code == status
    assert len(seen) == attempts
    error = response.json()["error"]
    assert error["code"] == code
    assert error["request_id"] == str(REQUEST_ID)
    assert "upstream internal details" not in response.text


def test_retries_a_timeout_with_same_request_id_and_caches_success(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            raise httpx.ReadTimeout("contract timeout", request=request)
        return httpx.Response(200, json=payload())

    bad_id = "not-a-uuid"
    with TestClient(build_test_app(monkeypatch, respond)) as client:
        first = client.get(PREFIX + "/overview", headers={**HEADERS, "X-Request-Id": bad_id})
        second = client.get(PREFIX + "/csat", headers=HEADERS)

    assert first.status_code == second.status_code == 200
    assert len(seen) == 2
    request_id = first.headers["X-Request-Id"]
    assert str(UUID(request_id)) == request_id
    assert request_id != bad_id
    assert {request.headers["X-Request-Id"] for request in seen} == {request_id}
    assert all(request.extensions["timeout"]["read"] == 2 for request in seen)
    assert second.headers["X-Request-Id"] == str(REQUEST_ID)


def test_missing_api_settings_leave_health_available_but_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        pytest.fail("There is no configured session API")

    with TestClient(build_test_app(monkeypatch, respond, configured=False)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").json() == {"status": "not_ready"}
        response = client.get(PREFIX + "/overview", headers=HEADERS)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_unlisted_analytics_route_is_not_accessible_to_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload(role="operator_l1"))

    with TestClient(build_test_app(monkeypatch, respond)) as client:
        response = client.get(PREFIX + "/other", headers=HEADERS)
    assert response.status_code == 403


def test_settings_accept_contract_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SLA_API_BASE_URL", raising=False)
    monkeypatch.delenv("SLA_AUTH_CACHE_TTL", raising=False)
    monkeypatch.setenv("API_BASE_URL", "http://main-api:8080")
    monkeypatch.setenv("AUTH_CACHE_TTL", "15s")

    settings = Settings()
    assert str(getattr(settings, "api_base_url", None)) == "http://main-api:8080/"
    assert settings.auth_cache_ttl == 15
