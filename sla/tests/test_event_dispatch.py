import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest

import event_dispatch
from event_consumer import InvalidIncomingEvent
from message_rating_events import MessageCreated
from rating_processing import TicketRating
from ticket_events import TicketStateNotReady
from ticket_state import TicketAssignment, TicketCreation, TicketEscalation, TicketStatusChange

CONTRACT_EXAMPLES = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"

EVENT_CASES = [
    ("ticket_created", TicketCreation, "apply_ticket_event"),
    ("ticket_status_changed", TicketStatusChange, "apply_ticket_event"),
    ("ticket_assigned", TicketAssignment, "apply_ticket_event"),
    ("ticket_escalated", TicketEscalation, "apply_ticket_event"),
    ("message_created", MessageCreated, "apply_message_rating_event"),
    ("ticket_rated", TicketRating, "apply_message_rating_event"),
]


def example(name: str) -> dict:
    return json.loads((CONTRACT_EXAMPLES / f"analytics_{name}.json").read_bytes())


@pytest.mark.parametrize(("name", "operation_type", "handler"), EVENT_CASES)
def test_dispatches_each_supported_event_to_its_handler(
    monkeypatch: pytest.MonkeyPatch, name: str, operation_type: type, handler: str,
) -> None:
    ticket_handler = AsyncMock(return_value=False)
    message_handler = AsyncMock(return_value=False)
    monkeypatch.setattr(event_dispatch, "apply_ticket_event", ticket_handler, raising=False)
    monkeypatch.setattr(event_dispatch, "apply_message_rating_event", message_handler, raising=False)
    selected, other = (
        (ticket_handler, message_handler) if handler == "apply_ticket_event" else (message_handler, ticket_handler)
    )
    event = example(name)
    event["payload"]["company_id"] = str(uuid4())
    company_id = UUID(event["company_id"])
    connection = Mock()

    decoded = event_dispatch.decode_sla_event(event)
    assert decoded is not None
    assert decoded.event_id == UUID(event["event_id"])
    assert decoded.company_id == company_id
    selected.assert_not_awaited()

    asyncio.run(decoded.apply(connection))

    selected.assert_awaited_once()
    other.assert_not_awaited()
    invoked_connection, operation = selected.call_args.args
    assert invoked_connection is connection
    assert isinstance(operation, operation_type)
    data = operation.data if isinstance(operation, MessageCreated) else operation
    assert data.company_id == company_id
    assert data.ticket_id == UUID(event["payload"]["ticket_id"])


@pytest.mark.parametrize("event_type", ["company.schedule_updated", "company.sla_policy_updated", "future.event"])
def test_accepts_but_ignores_events_without_an_sla_handler(event_type: str) -> None:
    event = example("ticket_created")
    event["event_type"] = event_type
    event["payload"] = {}

    assert event_dispatch.decode_sla_event(event) is None


def test_rejects_an_invalid_envelope() -> None:
    event = example("ticket_created")
    event["schema_version"] = 2

    with pytest.raises(InvalidIncomingEvent):
        event_dispatch.decode_sla_event(event)


@pytest.mark.parametrize("name", [case[0] for case in EVENT_CASES])
def test_marks_invalid_payloads_as_permanent_errors(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    ticket_handler, message_handler = AsyncMock(), AsyncMock()
    monkeypatch.setattr(event_dispatch, "apply_ticket_event", ticket_handler, raising=False)
    monkeypatch.setattr(event_dispatch, "apply_message_rating_event", message_handler, raising=False)
    event = example(name)
    event["payload"] = {}

    decoded = event_dispatch.decode_sla_event(event)
    assert decoded is not None
    with pytest.raises(InvalidIncomingEvent):
        asyncio.run(decoded.apply(Mock()))

    ticket_handler.assert_not_awaited()
    message_handler.assert_not_awaited()


def test_preserves_temporary_handler_failure_for_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    error = TicketStateNotReady("ticket state is missing")
    monkeypatch.setattr(event_dispatch, "apply_ticket_event", AsyncMock(side_effect=error), raising=False)
    decoded = event_dispatch.decode_sla_event(example("ticket_status_changed"))
    assert decoded is not None

    with pytest.raises(TicketStateNotReady) as raised:
        asyncio.run(decoded.apply(Mock()))

    assert raised.value is error
