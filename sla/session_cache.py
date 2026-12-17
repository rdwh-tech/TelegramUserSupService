from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from math import isfinite
from time import monotonic
from uuid import UUID

import httpx

from session_client import SessionUnauthorized, UserSession, validate_session


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SessionCache:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        ttl_seconds: float = 60,
        max_entries: int = 1024,
        now: Callable[[], datetime] = _utc_now,
        elapsed: Callable[[], float] = monotonic,
    ) -> None:
        if not isfinite(ttl_seconds) or ttl_seconds < 0:
            raise ValueError("ttl_seconds must be finite and non-negative")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")

        self._client = client
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._now = now
        self._elapsed = elapsed
        self._entries: OrderedDict[bytes, tuple[float, UserSession]] = OrderedDict()

    async def get(self, *, token: str, request_id: UUID) -> UserSession:
        """Return a still-valid session or validate the token through the main API."""
        key = sha256(token.encode()).digest()
        entry = self._entries.get(key)
        if entry is not None:
            deadline, session = entry
            if self._elapsed() < deadline and self._now() < session.session_expires_at:
                self._entries.move_to_end(key)
                return session
            del self._entries[key]

        session = await validate_session(self._client, token=token, request_id=request_id)
        remaining = (session.session_expires_at - self._now()).total_seconds()
        if remaining <= 0:
            raise SessionUnauthorized("Session is no longer active")
        if self._ttl_seconds > 0:
            deadline = self._elapsed() + min(self._ttl_seconds, remaining)
            self._entries[key] = (deadline, session)
            self._entries.move_to_end(key)
            if len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return session
