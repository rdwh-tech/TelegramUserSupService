import asyncio
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest

from session_client import (
    SessionAccessDenied,
    SessionServiceUnavailable,
    SessionUnauthorized,
    validate_session,
)

TOKEN = "fixture-token"
REQUEST_ID = UUID("5979691d-f67a-4c85-92de-203fcb4a94bc")
USER_ID = UUID("8cb36d3a-ac56-4ef6-aa74-b3fca6184fd4")
COMPANY_ID = UUID("0b1c9a3e-5d0e-4c53-9d6e-0a7f2f6c1b11")
EXPIRES = datetime(2099, 1, 1, 10, tzinfo=UTC)


def payload(**changes: object) -> dict[str, object]:
    return {
        "user_id": str(USER_ID),
        "company_id": str(COMPANY_ID),
        "role": "admin",
        "session_expires_at": EXPIRES.isoformat(),
        **changes,
    }


@pytest.mark.parametrize("role", ["admin", "operator_l1", "operator_l2"])
def test_validate_session_uses_internal_bearer_contract(role: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url == "http://main-api/internal/auth/v1/session"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["X-Request-Id"] == str(REQUEST_ID)
        return httpx.Response(200, json=payload(role=role))

    async def check() -> None:
        async with httpx.AsyncClient(
            base_url="http://main-api", transport=httpx.MockTransport(respond),
        ) as client:
            session = await validate_session(client, token=TOKEN, request_id=REQUEST_ID)
        assert session.user_id == USER_ID
        assert session.company_id == COMPANY_ID
        assert session.role == role
        assert session.session_expires_at == EXPIRES

    asyncio.run(check())


@pytest.mark.parametrize(
    ("status_code", "error"),
    [
        (401, SessionUnauthorized),
        (403, SessionAccessDenied),
        (400, SessionServiceUnavailable),
        (500, SessionServiceUnavailable),
        (503, SessionServiceUnavailable),
    ],
)
def test_validate_session_maps_api_failures_without_returning_the_response_body(
    status_code: int, error: type[Exception],
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": {"message": TOKEN}})

    async def check() -> None:
        async with httpx.AsyncClient(
            base_url="http://main-api", transport=httpx.MockTransport(respond),
        ) as client:
            with pytest.raises(error) as failure:
                await validate_session(client, token=TOKEN, request_id=REQUEST_ID)
        assert TOKEN not in str(failure.value)

    asyncio.run(check())


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
def test_validate_session_maps_network_failures(error: type[httpx.RequestError]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        raise error(TOKEN, request=request)

    async def check() -> None:
        async with httpx.AsyncClient(
            base_url="http://main-api", transport=httpx.MockTransport(respond),
        ) as client:
            with pytest.raises(SessionServiceUnavailable) as failure:
                await validate_session(client, token=TOKEN, request_id=REQUEST_ID)
        assert TOKEN not in str(failure.value)

    asyncio.run(check())


@pytest.mark.parametrize(
    "broken",
    [
        '{"detail":"invalid session reply"}',
        '{"role":',
        payload(company_id=None),
        payload(company_id=str(UUID(int=0))),
        payload(user_id="not-a-uuid"),
        payload(role="unassigned_operator"),
        payload(session_expires_at="2099-01-01T10:00:00"),
        payload(session_expires_at=4_000_000_000),
    ],
)
def test_validate_session_rejects_untrustworthy_success_responses(broken: str | dict[str, object]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if isinstance(broken, str):
            return httpx.Response(200, text=broken)
        return httpx.Response(200, json=broken)

    async def check() -> None:
        async with httpx.AsyncClient(
            base_url="http://main-api", transport=httpx.MockTransport(respond),
        ) as client:
            with pytest.raises(SessionServiceUnavailable):
                await validate_session(client, token=TOKEN, request_id=REQUEST_ID)

    asyncio.run(check())


def test_validate_session_rejects_a_successful_but_expired_session() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload(session_expires_at="2000-01-01T00:00:00Z"))

    async def check() -> None:
        async with httpx.AsyncClient(
            base_url="http://main-api", transport=httpx.MockTransport(respond),
        ) as client:
            with pytest.raises(SessionUnauthorized):
                await validate_session(client, token=TOKEN, request_id=REQUEST_ID)

    asyncio.run(check())


def test_validate_session_does_not_follow_redirects_even_if_the_http_client_allows_them() -> None:
    paths = []

    def respond(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(302, headers={"Location": "/other"})

    async def check() -> None:
        async with httpx.AsyncClient(
            base_url="http://main-api", transport=httpx.MockTransport(respond), follow_redirects=True,
        ) as client:
            with pytest.raises(SessionServiceUnavailable):
                await validate_session(client, token=TOKEN, request_id=REQUEST_ID)
        assert paths == ["/internal/auth/v1/session"]

    asyncio.run(check())
