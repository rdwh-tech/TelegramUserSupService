import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest

import session_cache
from session_cache import SessionCache
from session_client import (
    SessionAccessDenied,
    SessionServiceUnavailable,
    SessionUnauthorized,
    UserSession,
)

START = datetime(2026, 12, 8, 10, tzinfo=UTC)
TOKEN = "fixture-secret-token"
REQUEST_ID = UUID("5979691d-f67a-4c85-92de-203fcb4a94bc")


class Clock:
    def __init__(self) -> None:
        self.wall = START
        self.seconds = 0.0

    def now(self) -> datetime:
        return self.wall

    def elapsed(self) -> float:
        return self.seconds

    def advance(self, seconds: int) -> None:
        self.wall += timedelta(seconds=seconds)
        self.seconds += seconds


def session(expires_at: datetime = START + timedelta(minutes=10)) -> UserSession:
    return UserSession(
        user_id=uuid4(), company_id=uuid4(), role="admin", session_expires_at=expires_at,
    )


def test_success_is_cached_by_hash_and_hits_do_not_extend_the_default_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        clock = Clock()
        client = Mock()
        original, refreshed = session(), session()
        validate = AsyncMock(side_effect=[original, refreshed])
        monkeypatch.setattr(session_cache, "validate_session", validate, raising=False)
        cache = SessionCache(client, now=clock.now, elapsed=clock.elapsed)

        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == original
        assert list(cache._entries) == [sha256(TOKEN.encode()).digest()]
        clock.advance(30)
        assert await cache.get(token=TOKEN, request_id=uuid4()) == original
        validate.assert_awaited_once_with(client, token=TOKEN, request_id=REQUEST_ID)

        clock.advance(30)
        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == refreshed
        assert validate.await_count == 2

    asyncio.run(check())


@pytest.mark.parametrize("clock_rewinds", [False, True])
def test_cache_reload_is_limited_by_session_expiry(
    monkeypatch: pytest.MonkeyPatch, clock_rewinds: bool,
) -> None:
    async def check() -> None:
        clock = Clock()
        original = session(START + timedelta(seconds=10))
        refreshed = session()
        validate = AsyncMock(side_effect=[original, refreshed])
        monkeypatch.setattr(session_cache, "validate_session", validate, raising=False)
        cache = SessionCache(Mock(), ttl_seconds=60, now=clock.now, elapsed=clock.elapsed)

        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == original
        clock.advance(9)
        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == original
        assert validate.await_count == 1
        clock.advance(1)
        if clock_rewinds:
            clock.wall -= timedelta(minutes=1)
        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == refreshed

    asyncio.run(check())


@pytest.mark.parametrize("error", [SessionUnauthorized, SessionAccessDenied, SessionServiceUnavailable])
def test_cache_retries_after_any_validation_failure(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception],
) -> None:
    async def check() -> None:
        clock = Clock()
        restored = session()
        validate = AsyncMock(side_effect=[error("temporary result"), restored])
        monkeypatch.setattr(session_cache, "validate_session", validate, raising=False)
        cache = SessionCache(Mock(), now=clock.now, elapsed=clock.elapsed)

        with pytest.raises(error):
            await cache.get(token=TOKEN, request_id=REQUEST_ID)
        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == restored
        assert validate.await_count == 2

    asyncio.run(check())


def test_cache_keeps_recent_tokens_when_it_reaches_the_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        clock = Clock()
        first, second, third, refreshed_second = (session() for _ in range(4))
        validate = AsyncMock(side_effect=[first, second, third, refreshed_second])
        monkeypatch.setattr(session_cache, "validate_session", validate, raising=False)
        cache = SessionCache(Mock(), max_entries=2, now=clock.now, elapsed=clock.elapsed)

        assert await cache.get(token="first", request_id=REQUEST_ID) == first
        assert await cache.get(token="second", request_id=REQUEST_ID) == second
        assert await cache.get(token="first", request_id=REQUEST_ID) == first
        assert await cache.get(token="third", request_id=REQUEST_ID) == third
        assert await cache.get(token="first", request_id=REQUEST_ID) == first
        assert await cache.get(token="second", request_id=REQUEST_ID) == refreshed_second
        assert validate.await_count == 4

    asyncio.run(check())


def test_expired_result_from_api_is_rejected_and_never_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        clock = Clock()
        valid = session()
        validate = AsyncMock(side_effect=[session(START), valid])
        monkeypatch.setattr(session_cache, "validate_session", validate, raising=False)
        cache = SessionCache(Mock(), now=clock.now, elapsed=clock.elapsed)

        with pytest.raises(SessionUnauthorized):
            await cache.get(token=TOKEN, request_id=REQUEST_ID)
        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == valid
        assert validate.await_count == 2

    asyncio.run(check())


def test_zero_ttl_disables_caching(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        clock = Clock()
        first, second = session(), session()
        validate = AsyncMock(side_effect=[first, second])
        monkeypatch.setattr(session_cache, "validate_session", validate, raising=False)
        cache = SessionCache(Mock(), ttl_seconds=0, now=clock.now, elapsed=clock.elapsed)

        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == first
        assert await cache.get(token=TOKEN, request_id=REQUEST_ID) == second
        assert validate.await_count == 2

    asyncio.run(check())
