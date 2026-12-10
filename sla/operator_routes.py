from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/analytics/v1", tags=["analytics"])


@router.get("/operators/stats")
async def operator_list_stats(request: Request) -> JSONResponse:
    raise NotImplementedError


@router.get("/operators/{operator_id}/stats")
async def operator_detail_stats(request: Request, operator_id: str) -> JSONResponse:
    raise NotImplementedError
