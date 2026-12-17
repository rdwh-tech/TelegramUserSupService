from dataclasses import replace
from datetime import UTC, datetime, time
from uuid import UUID

import pytest

from metrics_persistence import TicketTimers
from ticket_sla_status import build_ticket_sla_status
from working_hours import WorkingSchedule

TICKET_ID = UUID(int=42)


def instant(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def timers() -> TicketTimers:
    return TicketTimers(
        schedule=WorkingSchedule("UTC", {day: (time(9), time(18)) for day in range(1, 6)}),
        started_at=instant(7, 9),
        frt_started_at=instant(7, 9),
        frt_limit_minutes=15,
        ttr_limit_minutes=120,
        first_response_at=None,
        closed_at=None,
    )


def test_ticket_status_contains_both_timers_and_one_calculation_time(timers: TicketTimers) -> None:
    now = instant(7, 9, 12)
    status = build_ticket_sla_status(TICKET_ID, "l1", timers, now=now)

    assert status == {
        "ticket_id": TICKET_ID,
        "escalation_level": "l1",
        "sla_status": "warning",
        "is_paused": False,
        "frt": {
            "limit_minutes": 15,
            "deadline_at": instant(7, 9, 15),
            "remaining_working_minutes": 3,
            "actual_minutes": None,
            "is_breached": False,
        },
        "ttr": {
            "limit_minutes": 120,
            "deadline_at": instant(7, 11),
            "remaining_working_minutes": 108,
            "actual_minutes": None,
            "is_breached": False,
        },
        "calculated_at": now,
    }


@pytest.mark.parametrize(
    ("now", "paused", "remaining"),
    [
        (instant(11, 17, 58), False, 12),
        (instant(11, 18), True, 10),
        (instant(12, 12), True, 10),
        (instant(14, 8, 59), True, 10),
        (instant(14, 9), False, 10),
        (instant(14, 9, 2), False, 8),
    ],
)
def test_remaining_minutes_stay_constant_outside_each_shift(
    timers: TicketTimers, now: datetime, paused: bool, remaining: float,
) -> None:
    friday = instant(11, 17, 55)
    status = build_ticket_sla_status(
        TICKET_ID, "l1", replace(timers, started_at=friday, frt_started_at=friday), now=now,
    )

    assert status["is_paused"] == paused
    assert status["frt"]["deadline_at"] == instant(14, 9, 10)
    assert status["frt"]["remaining_working_minutes"] == remaining


@pytest.mark.parametrize(
    ("minute", "expected_status", "breached"),
    [(15, "warning", False), (16, "breached", True)],
)
def test_breach_starts_after_exact_deadline(
    timers: TicketTimers, minute: int, expected_status: str, breached: bool,
) -> None:
    status = build_ticket_sla_status(TICKET_ID, "l1", timers, now=instant(7, 9, minute))

    assert status["sla_status"] == expected_status
    assert status["frt"]["remaining_working_minutes"] == 0
    assert status["frt"]["is_breached"] == breached
    assert status["ttr"]["is_breached"] is False


@pytest.mark.parametrize(("minute", "breached"), [(8, False), (18, True)])
def test_first_response_switches_from_remaining_to_actual_minutes(
    timers: TicketTimers, minute: int, breached: bool,
) -> None:
    status = build_ticket_sla_status(
        TICKET_ID, "l1", replace(timers, first_response_at=instant(7, 9, minute)), now=instant(7, 9, 30),
    )

    assert status["frt"]["remaining_working_minutes"] is None
    assert status["frt"]["actual_minutes"] == minute
    assert status["frt"]["is_breached"] == breached
    assert status["ttr"]["remaining_working_minutes"] == 90


def test_closed_ticket_stops_both_timers_even_without_a_first_response(timers: TicketTimers) -> None:
    status = build_ticket_sla_status(
        TICKET_ID, "l1", replace(timers, closed_at=instant(7, 9, 20)), now=instant(12, 9),
    )

    assert status["is_paused"] is False
    assert status["frt"]["actual_minutes"] is None
    assert status["frt"]["remaining_working_minutes"] is None
    assert status["frt"]["is_breached"] is True
    assert status["ttr"]["remaining_working_minutes"] is None
    assert status["ttr"]["actual_minutes"] == 20
    assert status["ttr"]["is_breached"] is False


def test_escalation_uses_second_line_limits_with_existing_timer_starts(timers: TicketTimers) -> None:
    escalated = replace(
        timers, frt_started_at=instant(7, 9, 20), frt_limit_minutes=20, ttr_limit_minutes=240,
    )
    status = build_ticket_sla_status(TICKET_ID, "l2", escalated, now=instant(7, 9, 25))

    assert status["escalation_level"] == "l2"
    assert status["frt"]["limit_minutes"] == 20
    assert status["frt"]["deadline_at"] == instant(7, 9, 40)
    assert status["frt"]["remaining_working_minutes"] == 15
    assert status["ttr"]["limit_minutes"] == 240
    assert status["ttr"]["deadline_at"] == instant(7, 13)
