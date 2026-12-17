import json
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from rating_processing import decode_ticket_rating


@pytest.fixture
def example_event() -> dict:
    root = Path(__file__).resolve().parents[2]
    return json.loads((root / "backend/contracts/testdata/analytics_ticket_rated.json").read_bytes())


@pytest.mark.parametrize("score", [1, 5])
def test_decodes_ticket_rating_including_nullable_operator(example_event: dict, score: int) -> None:
    company_id = UUID(example_event["company_id"])
    payload = example_event["payload"]
    expected_operator = None if score == 1 else UUID(payload["handled_by_operator_id"])

    rating = decode_ticket_rating(company_id, {
        **payload,
        "score": score,
        "handled_by_operator_id": str(expected_operator) if expected_operator else None,
        "company_id": str(uuid4()),
    })

    assert rating.company_id == company_id
    assert rating.ticket_id == UUID(payload["ticket_id"])
    assert rating.score == score
    assert rating.handled_by_operator_id == expected_operator
    assert rating.rated_at == datetime.fromisoformat(payload["rated_at"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("score", 0), ("score", 6), ("score", True), ("score", "5"), ("score", 4.5),
        ("handled_by_operator_id", "not-a-uuid"), ("ticket_id", "not-a-uuid"),
        ("rated_at", "2026-11-19T11:20:00"), ("rated_at", 1_767_430_000),
    ],
)
def test_rejects_malformed_ticket_rating_payload(example_event: dict, field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        decode_ticket_rating(
            UUID(example_event["company_id"]), {**example_event["payload"], field: value}
        )
