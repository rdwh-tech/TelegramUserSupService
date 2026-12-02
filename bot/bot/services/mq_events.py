import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID


class InvalidEventError(ValueError):
    """Malformed or incomplete RabbitMQ event; send to dead-letter queue."""


class UnsupportedEventVersion(InvalidEventError):
    """Unknown schema_version; send to dead-letter queue."""


@dataclass(frozen=True, slots=True)
class BotEvent:
    event_id: str
    event_type: str
    schema_version: int
    occurred_at: datetime
    company_id: str
    correlation_id: str
    payload: dict


def _uuid4(data: dict, field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str):
        raise InvalidEventError(f"{field} must be a UUID v4 string")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise InvalidEventError(f"{field} must be a UUID v4 string") from exc
    if parsed.version != 4:
        raise InvalidEventError(f"{field} must be a UUID v4 string")
    return str(parsed)


def parse_event(raw: bytes | str) -> BotEvent:
    try:
        source = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        data = json.loads(source)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise InvalidEventError("Event must be UTF-8 JSON") from exc

    if not isinstance(data, dict):
        raise InvalidEventError("Event must be a JSON object")

    version = data.get("schema_version")
    if type(version) is not int:
        raise InvalidEventError("schema_version must be an integer")
    if version != 1:
        raise UnsupportedEventVersion(f"Unsupported schema_version: {version}")

    event_type = data.get("event_type")
    if not isinstance(event_type, str) or not event_type.strip():
        raise InvalidEventError("event_type must be a non-empty string")

    occurred_at = data.get("occurred_at")
    if not isinstance(occurred_at, str):
        raise InvalidEventError("occurred_at must be an ISO 8601 UTC timestamp")
    try:
        timestamp = datetime.fromisoformat(occurred_at)
    except ValueError as exc:
        raise InvalidEventError("Invalid occurred_at timestamp") from exc
    if timestamp.utcoffset() != timedelta(0):
        raise InvalidEventError("occurred_at must be UTC")

    payload = data.get("payload")
    if not isinstance(payload, dict):
        raise InvalidEventError("payload must be a JSON object")

    return BotEvent(
        event_id=_uuid4(data, "event_id"),
        event_type=event_type,
        schema_version=version,
        occurred_at=timestamp,
        company_id=_uuid4(data, "company_id"),
        correlation_id=_uuid4(data, "correlation_id"),
        payload=payload,
    )
