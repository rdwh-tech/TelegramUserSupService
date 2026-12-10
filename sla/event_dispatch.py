from event_consumer import EventToApply


def decode_sla_event(payload: dict[str, object]) -> EventToApply | None:
    """Resolve an incoming envelope to the SLA operation to run."""
    raise NotImplementedError
