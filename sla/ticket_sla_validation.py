from uuid import UUID


def parse_ticket_id(value: str) -> UUID:
    """Parse the ticket identifier from a B6 route."""
    raise NotImplementedError


def parse_ticket_ids(body: bytes) -> list[UUID]:
    """Parse the identifiers from a B7 JSON request."""
    raise NotImplementedError
