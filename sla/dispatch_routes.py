from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from database import company_transaction
from dispatch_facts import report
from operator_routes import OperatorPeriod, _error

router = APIRouter(prefix="/analytics/v1", tags=["analytics"])


class DispatchPeriod(OperatorPeriod):
    level: Literal["l1", "l2"] | None = None


@router.get("/dispatch")
async def dispatch_report(request: Request) -> JSONResponse:
    rid = getattr(request.state, "request_id", None) or uuid4()
    company = getattr(request.state, "company_id", None)
    if not isinstance(company, UUID) or not company.int:
        return _error(rid, 401, "UNAUTHORIZED", "A verified session is required")
    if getattr(request.state, "role", None) != "admin":
        return _error(rid, 403, "ACCESS_DENIED", "This route requires the admin role")
    try:
        q = DispatchPeriod.model_validate(dict(request.query_params))
    except ValidationError:
        return _error(rid, 422, "VALIDATION_ERROR", "Invalid dispatch filters")
    if not timedelta() < q.to_at - q.from_at <= timedelta(days=90):
        return _error(rid, 422, "VALIDATION_ERROR", "Period must be positive and at most 90 days")
    engine = getattr(request.state, "db_engine", None)
    if engine is None:
        return _error(rid, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")
    try:
        async with company_transaction(engine, company) as connection:
            data = await report(connection, company, q.from_at, q.to_at, q.operator_id, q.level)
    except SQLAlchemyError:
        return _error(rid, 503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable")
    return JSONResponse(jsonable_encoder(data), headers={"X-Request-Id": str(rid)})
