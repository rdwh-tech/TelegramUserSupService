from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/analytics/v1", tags=["analytics"])


@router.get("/overview")
async def overview(request: Request) -> JSONResponse:
    raise NotImplementedError


@router.get("/timeseries")
async def timeseries(request: Request) -> JSONResponse:
    raise NotImplementedError


@router.get("/csat")
async def csat(request: Request) -> JSONResponse:
    raise NotImplementedError
