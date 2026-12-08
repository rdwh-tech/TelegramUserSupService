from typing import Literal
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict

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
    raise NotImplementedError
