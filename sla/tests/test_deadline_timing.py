from datetime import UTC, datetime, time, timedelta

import pytest

from deadline_scheduler import next_timer_check
from working_hours import WorkingSchedule

START = datetime(2026, 12, 4, 14, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
TICK = datetime.resolution


@pytest.fixture
def schedule() -> WorkingSchedule:
    return WorkingSchedule(
        timezone="Europe/Moscow",
        shifts={day: (time(9), time(18)) for day in range(1, 6)},
    )


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (START + 6 * MINUTE, START + 7 * MINUTE),
        (START + 7 * MINUTE - TICK, START + 7 * MINUTE),
        (START + 7 * MINUTE, START + 10 * MINUTE + TICK),
        (START + 10 * MINUTE, START + 10 * MINUTE + TICK),
        (START + 10 * MINUTE + TICK, None),
        (START + 11 * MINUTE, None),
    ],
)
def test_next_timer_check_advances_past_each_threshold(
    schedule: WorkingSchedule, now: datetime, expected: datetime | None,
) -> None:
    assert next_timer_check(schedule, started_at=START, limit_minutes=10, now=now) == expected


def test_next_timer_check_resumes_when_working_time_continues(schedule: WorkingSchedule) -> None:
    end_of_shift = datetime(2026, 12, 4, 15, tzinfo=UTC)
    monday_open = datetime(2026, 12, 7, 6, tzinfo=UTC)
    assert next_timer_check(
        schedule, started_at=START, limit_minutes=60, now=end_of_shift,
    ) == monday_open + TICK


def test_next_timer_check_carries_warning_time_into_the_next_shift(schedule: WorkingSchedule) -> None:
    late_start = datetime(2026, 12, 4, 14, 58, tzinfo=UTC)
    monday_open = datetime(2026, 12, 7, 6, tzinfo=UTC)
    assert next_timer_check(
        schedule, started_at=late_start, limit_minutes=10, now=late_start,
    ) == monday_open + 5 * MINUTE


def test_next_timer_check_without_shifts_has_no_thresholds() -> None:
    schedule = WorkingSchedule(timezone="UTC", shifts={})
    assert next_timer_check(schedule, started_at=START, limit_minutes=10, now=START) is None


@pytest.mark.parametrize("limit_minutes", [0, -1])
def test_next_timer_check_rejects_non_positive_limits(
    schedule: WorkingSchedule, limit_minutes: int,
) -> None:
    with pytest.raises(ValueError, match="limit must be positive"):
        next_timer_check(schedule, started_at=START, limit_minutes=limit_minutes, now=START)
