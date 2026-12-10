import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from database import company_transaction
from ticket_sla_queries import read_saved_ticket_statuses
from ticket_sla_validation import parse_ticket_id, parse_ticket_ids

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analytics/v1", tags=["analytics"])
_TICKET_ROLES = {"admin", "operator_l1", "operator_l2"}


def _error(
    request_id: UUID,
    status: int,
    code: str,
    message: str,
    *,
    details: dict[str, object] | None = None,
) -> JSONResponse:
    headers = {"X-Request-Id": str(request_id)}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details, "request_id": str(request_id)}},
        status_code=status,
        headers=headers,
    )


async def _ticket_sla_response(request: Request, raw_ticket_id: str | None = None) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(request_id, UUID):
        request_id = uuid4()
    company_id = getattr(request.state, "company_id", None)
    if not isinstance(company_id, UUID) or company_id.int == 0:
        return _error(request_id, 401, "UNAUTHORIZED", "A verified session is required")
    if getattr(request.state, "role", None) not in _TICKET_ROLES:
        return _error(request_id, 403, "ACCESS_DENIED", "This route requires an operator or admin role")

    try:
        ticket_ids = (
            parse_ticket_ids(await request.body()) if raw_ticket_id is None else [parse_ticket_id(raw_ticket_id)]
        )
    except ValidationError as error:
        default_field = "ticket_id" if raw_ticket_id is not None else "body"
        fields = {
            (".".join(map(str, issue["loc"])) or default_field): issue["msg"]
            for issue in error.errors(include_url=False, include_context=False, include_input=False)
        }
        return _error(
            request_id, 422, "VALIDATION_ERROR", "Invalid ticket SLA request", details={"fields": fields},
        )

    headers = {"X-Request-Id": str(request_id)}
    if not ticket_ids:
        return JSONResponse({"items": [], "not_found": []}, headers=headers)

    engine = getattr(request.state, "db_engine", None)
    if engine is None:
        return _error(request_id, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")

    try:
        async with company_transaction(engine, company_id) as connection:
            statuses = await read_saved_ticket_statuses(
                connection, company_id=company_id, ticket_ids=ticket_ids, now=datetime.now(UTC),
            )
    except SQLAlchemyError:
        logger.exception("Could not read ticket SLA status for request %s", request_id)
        return _error(request_id, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")

    if raw_ticket_id is not None:
        ticket_id = ticket_ids[0]
        if ticket_id not in statuses:
            return _error(
                request_id, 404, "TICKET_NOT_FOUND", "Ticket not found", details={"ticket_id": str(ticket_id)},
            )
        return JSONResponse(jsonable_encoder(statuses[ticket_id]), headers=headers)

    return JSONResponse(
        jsonable_encoder({
            "items": [statuses[ticket_id] for ticket_id in ticket_ids if ticket_id in statuses],
            "not_found": [ticket_id for ticket_id in ticket_ids if ticket_id not in statuses],
        }),
        headers=headers,
    )


@router.get("/tickets/{ticket_id}/sla")
async def ticket_sla(request: Request, ticket_id: str) -> JSONResponse:
    """Return the operative SLA status of one ticket."""
    return await _ticket_sla_response(request, ticket_id)


@router.post("/tickets/sla-batch")
async def ticket_sla_batch(request: Request) -> JSONResponse:
    """Return operative SLA statuses for a batch of tickets."""
    return await _ticket_sla_response(request)
