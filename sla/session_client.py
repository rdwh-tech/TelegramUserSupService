from asyncio import timeout
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

type SessionRole = Literal["admin", "operator_l1", "operator_l2"]


class UserSession(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    user_id: UUID
    company_id: UUID
    role: SessionRole
    session_expires_at: AwareDatetime


class SessionUnauthorized(Exception):
    """The user does not have an active session."""


class SessionAccessDenied(Exception):
    """The user has no access to company data."""


class SessionServiceUnavailable(Exception):
    """The API could not reliably validate the session."""


async def validate_session(
    client: httpx.AsyncClient, *, token: str, request_id: UUID,
) -> UserSession:
    """Validate a Bearer token through the main API."""
    response = None
    for _ in range(2):
        try:
            async with timeout(2):
                response = await client.get(
                    "/internal/auth/v1/session",
                    headers={"Authorization": f"Bearer {token}", "X-Request-Id": str(request_id)},
                    follow_redirects=False, timeout=2,
                )
        except (httpx.RequestError, TimeoutError):
            response = None
        else:
            if response.status_code < 500:
                break

    if response is None:
        raise SessionServiceUnavailable("Session validation request failed")

    if response.status_code == 401:
        raise SessionUnauthorized("Session is not active")
    if response.status_code == 403:
        raise SessionAccessDenied("User has no access to company data")
    if response.status_code != 200:
        raise SessionServiceUnavailable("Unexpected response from session validation API")

    try:
        session = UserSession.model_validate_json(response.content)
    except ValidationError:
        raise SessionServiceUnavailable("Invalid session validation response") from None

    if session.user_id.int == 0 or session.company_id.int == 0:
        raise SessionServiceUnavailable("Invalid session user or company ID")
    if session.session_expires_at <= datetime.now(UTC):
        raise SessionUnauthorized("Session is no longer active")
    return session
