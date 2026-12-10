import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from ticket_sla_validation import parse_ticket_id, parse_ticket_ids

TICKET_ID = UUID("a55be7c5-9290-423a-b741-4029eb7af963")


def batch_body(ticket_ids: list[str]) -> bytes:
    return json.dumps({"ticket_ids": ticket_ids}).encode("utf-8")


@pytest.mark.parametrize("value", [str(TICKET_ID), str(TICKET_ID).upper()])
def test_b6_accepts_a_uuid(value: str) -> None:
    assert parse_ticket_id(value) == TICKET_ID


@pytest.mark.parametrize("value", ["not-a-uuid", "", "42", "{" + str(TICKET_ID)])
def test_b6_rejects_an_invalid_uuid(value: str) -> None:
    with pytest.raises(ValidationError) as raised:
        parse_ticket_id(value)

    assert raised.value.errors()[0]["type"] == "uuid_parsing"


def test_b7_preserves_order_and_duplicate_ids() -> None:
    other_ticket = UUID(int=42)
    body = batch_body([str(other_ticket), str(TICKET_ID), str(other_ticket)])

    assert parse_ticket_ids(body) == [other_ticket, TICKET_ID, other_ticket]


def test_b7_accepts_an_empty_batch() -> None:
    assert parse_ticket_ids(batch_body([])) == []


def test_b7_accepts_exactly_200_ids() -> None:
    ticket_ids = [UUID(int=index) for index in range(1, 201)]

    assert parse_ticket_ids(batch_body([str(value) for value in ticket_ids])) == ticket_ids


def test_b7_counts_all_ids_toward_the_limit_even_if_they_repeat() -> None:
    with pytest.raises(ValidationError) as raised:
        parse_ticket_ids(batch_body([str(TICKET_ID)] * 201))

    error = raised.value.errors()[0]
    assert error["loc"] == ("ticket_ids",)
    assert error["type"] == "too_long"
    assert error["ctx"]["max_length"] == 200


@pytest.mark.parametrize(
    ("body", "error_type"),
    [
        (b"{}", "missing"),
        (b'{"ticket_ids": null}', "list_type"),
        (b'{"ticket_ids": "not-a-list"}', "list_type"),
    ],
)
def test_b7_reports_wrong_or_missing_ticket_ids_field(body: bytes, error_type: str) -> None:
    with pytest.raises(ValidationError) as raised:
        parse_ticket_ids(body)

    error = raised.value.errors()[0]
    assert error["loc"] == ("ticket_ids",)
    assert error["type"] == error_type


@pytest.mark.parametrize(
    ("body", "error_type"),
    [
        (b'{"ticket_ids": ["not-a-uuid"]}', "uuid_parsing"),
        (b'{"ticket_ids": [42]}', "uuid_type"),
    ],
)
def test_b7_reports_the_index_of_an_invalid_uuid(body: bytes, error_type: str) -> None:
    with pytest.raises(ValidationError) as raised:
        parse_ticket_ids(body)

    error = raised.value.errors()[0]
    assert error["loc"] == ("ticket_ids", 0)
    assert error["type"] == error_type


@pytest.mark.parametrize(
    ("body", "error_type"),
    [(b"[]", "model_type"), (b'{"ticket_ids": [', "json_invalid")],
)
def test_b7_reports_invalid_json_or_wrong_body_shape(body: bytes, error_type: str) -> None:
    with pytest.raises(ValidationError) as raised:
        parse_ticket_ids(body)

    error = raised.value.errors()[0]
    assert error["loc"] == ()
    assert error["type"] == error_type
