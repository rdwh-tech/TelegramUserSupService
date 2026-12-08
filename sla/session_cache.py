from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID

import httpx

from session_client import UserSession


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
        self._client = client
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._now = now
        self._elapsed = elapsed

    async def get(self, *, token: str, request_id: UUID) -> UserSession:
        """Return a still-valid session or validate the token through the main API."""
        raise NotImplementedError
