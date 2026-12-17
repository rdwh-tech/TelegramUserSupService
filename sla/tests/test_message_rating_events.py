import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from message_rating_events import MessageCreated, decode_message_rating_event
from rating_processing import TicketRating


CONTRACT_EXAMPLES = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"


@pytest.mark.parametrize(
    ("name", "expected"), [("message_created", MessageCreated), ("ticket_rated", TicketRating)]
)
def test_decodes_messages_and_ratings_from_repository_examples(name: str, expected: type) -> None:
    event = json.loads((CONTRACT_EXAMPLES / f"analytics_{name}.json").read_bytes())
    company_id = UUID(event["company_id"])
    decoded = decode_message_rating_event(
        event["event_type"],
        company_id=company_id,
        payload={**event["payload"], "company_id": str(uuid4())},
    )

    assert isinstance(decoded, expected)
    if isinstance(decoded, MessageCreated):
        assert decoded.message_id == UUID(event["payload"]["message_id"])
        assert decoded.data.company_id == company_id
        assert decoded.data.has_text
    else:
        assert decoded.company_id == company_id
        assert decoded.score == event["payload"]["score"]


@pytest.mark.parametrize(
    ("field", "value"),
    [("content", "confidential chat text"), ("has_text", "true"), ("created_at", 1_767_430_000)],
)
def test_rejects_malformed_or_private_message_payloads(field: str, value: object) -> None:
    event = json.loads((CONTRACT_EXAMPLES / "analytics_message_created.json").read_bytes())
    with pytest.raises(ValidationError) as error:
        decode_message_rating_event(
            event["event_type"],
            company_id=UUID(event["company_id"]),
            payload={**event["payload"], field: value},
        )
    assert "confidential chat text" not in str(error.value)


def test_skips_events_outside_message_and_rating_handling() -> None:
    assert decode_message_rating_event("ticket.created", company_id=uuid4(), payload={}) is None
