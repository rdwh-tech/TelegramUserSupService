import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from dashboard_queries import (
    CSATDistribution,
    read_dashboard_buckets,
    read_dashboard_csat,
    read_dashboard_timeseries,
    read_ticket_overview,
    summarize_overview_dynamics,
)
from dashboard_validation import (
    CSATQuery,
    DashboardQuery,
    DashboardQueryError,
    OverviewQuery,
    TimeseriesQuery,
    validate_dashboard_query,
)
from database import company_transaction

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analytics/v1", tags=["analytics"])


def _error(
    request_id: UUID, status: int, code: str, message: str, *, fields: dict[str, str] | None = None,
) -> JSONResponse:
    headers = {"X-Request-Id": str(request_id)}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        {"error": {
            "code": code,
            "message": message,
            "details": {"fields": fields} if fields is not None else None,
            "request_id": str(request_id),
        }},
        status_code=status, headers=headers,
    )


def _utc_isoformat(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def _dashboard_response[QueryT: DashboardQuery](
    request: Request,
    model: type[QueryT],
    load: Callable[[AsyncConnection, UUID, QueryT], Awaitable[object]],
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(request_id, UUID):
        request_id = uuid4()
    company_id = getattr(request.state, "company_id", None)
    if not isinstance(company_id, UUID) or company_id.int == 0:
        return _error(request_id, 401, "UNAUTHORIZED", "A verified session is required")
    if getattr(request.state, "role", None) != "admin":
        return _error(request_id, 403, "ACCESS_DENIED", "This route requires the admin role")

    try:
        query = validate_dashboard_query(
            model, request.query_params,
            max_period_days=getattr(request.state, "max_dashboard_period_days", 366),
        )
    except DashboardQueryError as error:
        return _error(request_id, 422, "VALIDATION_ERROR", "Invalid dashboard query", fields=error.fields)

    engine = getattr(request.state, "db_engine", None)
    if engine is None:
        return _error(request_id, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")
    try:
        async with company_transaction(engine, company_id) as connection:
            payload = await load(connection, company_id, query)
    except SQLAlchemyError:
        logger.exception("Could not read dashboard data for request %s", request_id)
        return _error(request_id, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")

    return JSONResponse(
        jsonable_encoder(payload, custom_encoder={datetime: _utc_isoformat}),
        headers={"X-Request-Id": str(request_id)},
    )


async def _overview_payload(
    connection: AsyncConnection, company_id: UUID, query: OverviewQuery,
) -> dict[str, object]:
    filters = query.to_filters()
    metrics = await read_ticket_overview(connection, company_id=company_id, filters=filters)
    buckets = await read_dashboard_buckets(
        connection, company_id=company_id, filters=filters, granularity=query.granularity,
    )
    return {
        "period": {"from": filters.from_at, "to": filters.to_at},
        "metrics": metrics,
        "dynamics": summarize_overview_dynamics(buckets),
    }


async def _timeseries_payload(
    connection: AsyncConnection, company_id: UUID, query: TimeseriesQuery,
) -> dict[str, object]:
    points = await read_dashboard_timeseries(
        connection, company_id=company_id, filters=query.to_filters(),
        granularity=query.granularity, metric=query.metric,
    )
    return {"metric": query.metric, "granularity": query.granularity, "points": points}


async def _csat_payload(
    connection: AsyncConnection, company_id: UUID, query: CSATQuery,
) -> CSATDistribution:
    return await read_dashboard_csat(connection, company_id=company_id, filters=query.to_filters())


@router.get("/overview")
async def overview(request: Request) -> JSONResponse:
    return await _dashboard_response(request, OverviewQuery, _overview_payload)


@router.get("/timeseries")
async def timeseries(request: Request) -> JSONResponse:
    return await _dashboard_response(request, TimeseriesQuery, _timeseries_payload)


@router.get("/csat")
async def csat(request: Request) -> JSONResponse:
    return await _dashboard_response(request, CSATQuery, _csat_payload)
