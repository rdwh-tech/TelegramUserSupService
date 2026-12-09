import asyncio
from datetime import UTC, datetime

import pytest

from deadline_scheduler import run_deadline_scheduler


def test_scheduler_runs_immediately_and_repeats_until_stopped() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        calls: list[datetime] = []

        async def sweep(now: datetime) -> None:
            calls.append(now)
            if len(calls) == 2:
                stop.set()

        await asyncio.wait_for(run_deadline_scheduler(sweep, stop, interval_seconds=0.01), 1)
        assert len(calls) == 2
        assert all(now.tzinfo is UTC for now in calls)

    asyncio.run(check())


def test_scheduler_finishes_current_sweep_before_stopping() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        entered = asyncio.Event()
        resume = asyncio.Event()
        finished = asyncio.Event()

        async def sweep(now: datetime) -> None:
            entered.set()
            await resume.wait()
            finished.set()

        async with asyncio.TaskGroup() as tasks:
            scheduler = tasks.create_task(run_deadline_scheduler(sweep, stop))
            await entered.wait()
            stop.set()
            assert not scheduler.done()
            resume.set()

        assert finished.is_set()

    asyncio.run(asyncio.wait_for(check(), timeout=1))


def test_scheduler_does_not_start_when_already_stopped() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        stop.set()

        async def sweep(now: datetime) -> None:
            pytest.fail("A stopped scheduler must not start a sweep")

        await run_deadline_scheduler(sweep, stop)

    asyncio.run(check())


def test_scheduler_retries_after_a_logged_sweep_failure(caplog: pytest.LogCaptureFixture) -> None:
    async def check() -> None:
        stop = asyncio.Event()
        calls = 0

        async def sweep(now: datetime) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("test database unavailable")
            stop.set()

        await asyncio.wait_for(run_deadline_scheduler(sweep, stop, interval_seconds=0.01), 1)
        assert calls == 2

    asyncio.run(check())
    assert any(
        record.exc_info and str(record.exc_info[1]) == "test database unavailable"
        for record in caplog.records
    )


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_scheduler_rejects_an_invalid_interval(seconds: float) -> None:
    async def check() -> None:
        stop = asyncio.Event()

        async def sweep(now: datetime) -> None:
            pytest.fail("The interval must be validated before the first sweep")

        with pytest.raises(ValueError, match="interval_seconds"):
            await run_deadline_scheduler(sweep, stop, interval_seconds=seconds)

    asyncio.run(check())
