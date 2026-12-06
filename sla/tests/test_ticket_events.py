import json
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from ticket_events import decode_ticket_event
from ticket_state import TicketAssignment, TicketCreation, TicketEscalation, TicketStatusChange


CONTRACT_EXAMPLES = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("created", TicketCreation),
        ("status_changed", TicketStatusChange),
        ("assigned", TicketAssignment),
        ("escalated", TicketEscalation),
    ],
)
def test_decodes_ticket_event_examples_from_the_repository(name: str, expected: type) -> None:
    event = json.loads((CONTRACT_EXAMPLES / f"analytics_ticket_{name}.json").read_bytes())

    decoded = decode_ticket_event(
        event["event_type"],
        company_id=UUID(event["company_id"]),
        occurred_at=datetime.fromisoformat(event["occurred_at"]),
        payload=event["payload"],
    )

    assert isinstance(decoded, expected)
    assert decoded.company_id == UUID(event["company_id"])
    assert decoded.ticket_id == UUID(event["payload"]["ticket_id"])
    if isinstance(decoded, TicketCreation):
        assert decoded.policy == event["payload"]["sla_policy"]
        assert decoded.schedule == event["payload"]["schedule"]


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        ("created", "schedule", {"timezone": "Europe/Moscow", "days": []}),
        ("created", "sla_policy", {"l1": {"frt_limit_minutes": 0}}),
        ("status_changed", "new_status", "unknown"),
        ("status_changed", "changed_at", "2026-11-19T10:00:05"),
        ("assigned", "operator_id", "not-a-uuid"),
        ("assigned", "assigned_at", 1_767_430_000),
        ("escalated", "to_level", "l1"),
    ],
)
def test_rejects_malformed_ticket_event_payloads(name: str, field: str, value: object) -> None:
    event = json.loads((CONTRACT_EXAMPLES / f"analytics_ticket_{name}.json").read_bytes())

    with pytest.raises(ValidationError):
        decode_ticket_event(
            event["event_type"],
            company_id=UUID(event["company_id"]),
            occurred_at=datetime.fromisoformat(event["occurred_at"]),
            payload={**event["payload"], field: value},
        )


def test_ignores_event_types_handled_by_other_modules() -> None:
    event = json.loads((CONTRACT_EXAMPLES / "analytics_ticket_rated.json").read_bytes())

    assert decode_ticket_event(
        event["event_type"],
        company_id=UUID(event["company_id"]),
        occurred_at=datetime.fromisoformat(event["occurred_at"]),
        payload=event["payload"],
    ) is None


@pytest.mark.parametrize("problem", ["unknown_timezone", "duplicate_day", "reversed_hours", "zero_limit"])
def test_rejects_complete_snapshots_that_cannot_produce_a_deadline(problem: str) -> None:
    event = json.loads((CONTRACT_EXAMPLES / "analytics_ticket_created.json").read_bytes())
    payload = event["payload"]
    schedule = payload["schedule"]
    match problem:
        case "unknown_timezone":
            schedule["timezone"] = "Example/Unknown"
        case "duplicate_day":
            schedule["days"][1]["day_of_week"] = 1
        case "reversed_hours":
            schedule["days"][0]["end_time"] = "08:00"
        case "zero_limit":
            payload["sla_policy"]["l1"]["frt_limit_minutes"] = 0

    with pytest.raises(ValidationError):
        decode_ticket_event(
            event["event_type"],
            company_id=UUID(event["company_id"]),
            occurred_at=datetime.fromisoformat(event["occurred_at"]),
            payload=payload,
        )
