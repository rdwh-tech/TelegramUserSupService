from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sla_math import SLAResult

if TYPE_CHECKING:
    from aio_pika.abc import AbstractConnection


@dataclass(frozen=True)
class OutgoingSLAEvent:
    event_id: UUID
    correlation_id: UUID
    event_type: str
    body: bytes


def build_metrics_updated(
    *,
    event_id: UUID,
    company_id: UUID,
    correlation_id: UUID,
    ticket_id: UUID,
    calculated_at: datetime,
    result: SLAResult,
    previous: SLAResult | None = None,
    ticket_just_closed: bool = False,
) -> OutgoingSLAEvent | None:
    raise NotImplementedError


def build_sla_breached(
    *,
    event_id: UUID,
    company_id: UUID,
    correlation_id: UUID,
    ticket_id: UUID,
    metric: Literal["frt", "ttr"],
    deadline_at: datetime,
    breached_at: datetime,
    assigned_operator_id: UUID | None,
    escalation_level: Literal["l1", "l2"],
) -> OutgoingSLAEvent:
    raise NotImplementedError


async def publish_sla_event(connection: AbstractConnection, event: OutgoingSLAEvent) -> None:
    raise NotImplementedError
