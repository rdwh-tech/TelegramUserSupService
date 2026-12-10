import logging
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator
from sqlalchemy.exc import SQLAlchemyError

from database import company_transaction
from operator_stats import read_operator_stats

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analytics/v1", tags=["analytics"])
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
    re.IGNORECASE,
)


class OperatorPeriod(BaseModel):
    from_at: AwareDatetime = Field(alias="from")
    to_at: AwareDatetime = Field(alias="to")
    operator_id: UUID | None = None

    @field_validator("from_at", "to_at", mode="before")
    @classmethod
    def to_utc(cls, value: object) -> datetime:
        if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
            raise ValueError("Use an ISO 8601 date-time with a UTC offset")
        try:
            return datetime.fromisoformat(value.upper()).astimezone(UTC)
        except (ValueError, OverflowError):
            raise ValueError("Date-time is outside the supported UTC range") from None


def _error(
    request_id: UUID, status: int, code: str, message: str, *, fields: dict[str, str] | None = None,
) -> JSONResponse:
    headers = {"X-Request-Id": str(request_id)}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        {"error": {
            "code": code, "message": message,
            "details": {"fields": fields} if fields is not None else None,
            "request_id": str(request_id),
        }},
        status_code=status, headers=headers,
    )


async def _stats_response(request: Request, operator_id: str | None = None) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(request_id, UUID):
        request_id = uuid4()
    company_id = getattr(request.state, "company_id", None)
    if not isinstance(company_id, UUID) or company_id.int == 0:
        return _error(request_id, 401, "UNAUTHORIZED", "A verified session is required")
    if getattr(request.state, "role", None) != "admin":
        return _error(request_id, 403, "ACCESS_DENIED", "This route requires the admin role")

    params = {name: request.query_params[name] for name in ("from", "to") if name in request.query_params}
    if operator_id is not None:
        params["operator_id"] = operator_id
    try:
        query = OperatorPeriod.model_validate(params)
    except ValidationError as error:
        fields = {
            str(issue["loc"][0]): issue["msg"]
            for issue in error.errors(include_url=False, include_context=False, include_input=False)
        }
        return _error(request_id, 422, "VALIDATION_ERROR", "Invalid operator stats query", fields=fields)

    span = query.to_at - query.from_at
    limit = getattr(request.state, "max_dashboard_period_days", 366)
    if span < timedelta() or span > timedelta(days=limit):
        return _error(
            request_id, 422, "VALIDATION_ERROR", "Invalid reporting period",
            fields={"to": f"Must be on or after from and within {limit} days"},
        )

    engine = getattr(request.state, "db_engine", None)
    if engine is None:
        return _error(request_id, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")
    try:
        async with company_transaction(engine, company_id) as connection:
            rows = await read_operator_stats(
                connection, company_id=company_id, from_at=query.from_at, to_at=query.to_at,
                operator_id=query.operator_id,
            )
    except SQLAlchemyError:
        logger.exception("Could not read operator statistics for request %s", request_id)
        return _error(request_id, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")

    if operator_id is not None and not rows:
        return _error(request_id, 404, "NOT_FOUND", "Operator not found")

    payload = {"items": rows} if operator_id is None else rows[0]
    return JSONResponse(jsonable_encoder(payload), headers={"X-Request-Id": str(request_id)})


@router.get("/operators/stats")
async def operator_list_stats(request: Request) -> JSONResponse:
    return await _stats_response(request)


@router.get("/operators/{operator_id}/stats")
async def operator_detail_stats(request: Request, operator_id: str) -> JSONResponse:
    return await _stats_response(request, operator_id)
