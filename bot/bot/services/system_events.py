from datetime import datetime

from bot import texts


class InvalidSystemEventPayloadError(ValueError):
    """Malformed payload of a documented system event."""


_TICKET_STATUSES = frozenset({"new", "in_progress", "waiting_client", "closed"})
_TRIGGER_TRANSITIONS = {
    "operator_wait_client": "waiting_client",
    "client_message": "in_progress",
    "client_reopen": "new",
    "operator_reopen": "new",
}


def ticket_status_notification(payload: dict, ticket_number: int) -> str | None:
    old_status = payload.get("old_status")
    new_status = payload.get("new_status")
    trigger_type = payload.get("trigger_type")
    if (not isinstance(old_status, str) or not isinstance(new_status, str)
            or old_status not in _TICKET_STATUSES or new_status not in _TICKET_STATUSES):
        raise InvalidSystemEventPayloadError("invalid old_status or new_status")
    # L1 returns to new; L2 remains in_progress with no assignee.
    # This is the only supported same-status transition.
    if trigger_type == "system_reassign":
        if old_status not in {"in_progress", "waiting_client"} or new_status not in {"new", "in_progress"}:
            raise InvalidSystemEventPayloadError("invalid system_reassign transition")
        return texts.TICKET_RETURNED_TO_QUEUE.format(ticket_number=ticket_number)
    if old_status == new_status:
        raise InvalidSystemEventPayloadError("status did not change")
    if not isinstance(trigger_type, str) or trigger_type not in _TRIGGER_TRANSITIONS:
        raise InvalidSystemEventPayloadError("unknown trigger_type")
    if _TRIGGER_TRANSITIONS[trigger_type] != new_status:
        raise InvalidSystemEventPayloadError("trigger_type and new_status disagree")

    if new_status == "waiting_client":
        return texts.TICKET_WAITING_CLIENT.format(ticket_number=ticket_number)
    if new_status == "new":
        return texts.TICKET_REOPENED.format(ticket_number=ticket_number)
    # ``client_message`` transitions waiting_client -> in_progress.
    return None


async def refresh_company_config(api: object, payload: dict) -> None:
    changed = payload.get("changed")
    if not isinstance(changed, list) or not all(
        isinstance(field, str) and field for field in changed
    ):
        raise InvalidSystemEventPayloadError("changed must be a list of strings")

    await api.get_config(refresh=True)
    await api.get_faq(refresh=True)


def validate_bot_replaced(payload: dict) -> None:
    value = payload.get("replaced_at")
    if not isinstance(value, str) or not value.endswith("Z"):
        raise InvalidSystemEventPayloadError("replaced_at must be UTC ISO 8601")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise InvalidSystemEventPayloadError("replaced_at must be UTC ISO 8601") from exc
    if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
        raise InvalidSystemEventPayloadError("replaced_at must be UTC ISO 8601")
