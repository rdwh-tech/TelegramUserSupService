import re
from uuid import UUID, uuid4

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from session_client import SessionAccessDenied, SessionServiceUnavailable, SessionUnauthorized

ANALYTICS_PREFIX = "/analytics/v1"
BEARER_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")
TICKET_SLA_PATH = re.compile(r"/tickets/[^/]+/sla")


def _request_id(raw: str) -> UUID:
    try:
        value = UUID(raw)
    except ValueError:
        return uuid4()
    return value if str(value) == raw else uuid4()


def _bearer_token(request: Request) -> str | None:
    values = request.headers.getlist("Authorization")
    if len(values) != 1:
        return None
    parts = values[0].split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not BEARER_TOKEN.fullmatch(parts[1]):
        return None
    return parts[1]


def _auth_error(status: int, code: str, message: str, request_id: UUID) -> JSONResponse:
    headers = {"X-Request-Id": str(request_id)}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": None, "request_id": str(request_id)}},
        status_code=status, headers=headers,
    )


class SessionMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Authenticate analytics requests and enforce access by endpoint."""
        path = request.url.path
        if path != ANALYTICS_PREFIX and not path.startswith(ANALYTICS_PREFIX + "/"):
            return await call_next(request)

        request_id = _request_id(request.headers.get("X-Request-Id", ""))
        request.state.request_id = request_id
        token = _bearer_token(request)
        if token is None:
            return _auth_error(401, "UNAUTHORIZED", "A Bearer token is required", request_id)

        cache = getattr(request.state, "session_cache", None)
        try:
            if cache is None:
                raise SessionServiceUnavailable
            session = await cache.get(token=token, request_id=request_id)
        except SessionUnauthorized:
            return _auth_error(401, "UNAUTHORIZED", "Session is not active", request_id)
        except SessionAccessDenied:
            return _auth_error(403, "ACCESS_DENIED", "Access denied", request_id)
        except SessionServiceUnavailable:
            return _auth_error(503, "SERVICE_UNAVAILABLE", "Session validation is unavailable", request_id)

        route = path.removeprefix(ANALYTICS_PREFIX).removesuffix("/")
        operator_route = (
            request.method == "GET" and TICKET_SLA_PATH.fullmatch(route) is not None
            or request.method == "POST" and route == "/tickets/sla-batch"
        )
        if session.role != "admin" and not operator_route:
            return _auth_error(403, "ACCESS_DENIED", "This route requires the admin role", request_id)

        request.state.user_id = session.user_id
        request.state.company_id = session.company_id
        request.state.role = session.role
        response = await call_next(request)
        response.headers["X-Request-Id"] = str(request_id)
        return response
