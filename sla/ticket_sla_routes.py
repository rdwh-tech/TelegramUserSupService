from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/analytics/v1", tags=["analytics"])


@router.get("/tickets/{ticket_id}/sla")
async def ticket_sla(request: Request, ticket_id: str) -> JSONResponse:
    """Return the operative SLA status of one ticket."""
    raise NotImplementedError


@router.post("/tickets/sla-batch")
async def ticket_sla_batch(request: Request) -> JSONResponse:
    """Return operative SLA statuses for a batch of tickets."""
    raise NotImplementedError
