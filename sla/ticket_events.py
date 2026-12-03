import re
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from ticket_state import (
    EscalationLevel,
    StatusChangeResult,
    TicketAssignment,
    TicketCreation,
    TicketEscalation,
    TicketStatus,
    TicketStatusChange,
    apply_status_change,
    apply_ticket_assignment,
    apply_ticket_creation,
    apply_ticket_escalation,
)


type TicketOperation = TicketCreation | TicketStatusChange | TicketAssignment | TicketEscalation


class TicketStateNotReady(LookupError):
    """The transition arrived before this company has a state row for the ticket."""


def _require_timestamp_string(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})",
        value,
    ) is None:
        raise ValueError("the event timestamp must be a date-time string with a UTC offset")
    return value


type Timestamp = Annotated[AwareDatetime, BeforeValidator(_require_timestamp_string)]
type PolicyNumber = Annotated[int, Field(strict=True, ge=1)]
type ClockTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="allow")


class _Limits(_Snapshot):
    frt_limit_minutes: PolicyNumber
    ttr_limit_minutes: PolicyNumber
    art_limit_minutes: PolicyNumber


class _Policy(_Snapshot):
    policy_id: UUID
    version: PolicyNumber
    l1: _Limits
    l2: _Limits


class _ScheduleDay(_Snapshot):
    day_of_week: Annotated[int, Field(strict=True, ge=1, le=7)]
    is_working_day: StrictBool
    start_time: ClockTime | None
    end_time: ClockTime | None

    @model_validator(mode="after")
    def validate_shift(self) -> Self:
        if self.is_working_day and (
            self.start_time is None or self.end_time is None or self.start_time >= self.end_time
        ):
            raise ValueError("working days must have an opening time before the closing time")
        return self


class _Schedule(_Snapshot):
    timezone: str
    days: Annotated[list[_ScheduleDay], Field(min_length=7, max_length=7)]

    @model_validator(mode="after")
    def validate_calendar(self) -> Self:
        if len({day.day_of_week for day in self.days}) != 7:
            raise ValueError("every weekday must occur exactly once")
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as error:
            raise ValueError("the schedule timezone is unknown") from error
        return self


class _TicketPayload(BaseModel):
    ticket_id: UUID


class _CreatedPayload(_TicketPayload):
    ticket_number: int
    client_id: UUID
    status: TicketStatus
    escalation_level: EscalationLevel
    created_at: Timestamp
    sla_policy: _Policy
    schedule: _Schedule


class _StatusChangedPayload(_TicketPayload):
    old_status: TicketStatus
    new_status: TicketStatus
    trigger_type: str
    changed_by_user_id: UUID | None
    escalation_level: EscalationLevel
    assigned_operator_id: UUID | None
    changed_at: Timestamp


class _AssignedPayload(_TicketPayload):
    operator_id: UUID
    escalation_level: EscalationLevel
    assigned_at: Timestamp


class _EscalatedPayload(_TicketPayload):
    escalated_by_user_id: UUID
    from_level: Literal["l1"]
    to_level: Literal["l2"]
    reason: str | None
    escalated_at: Timestamp


def decode_ticket_event(
    event_type: str,
    *,
    company_id: UUID,
    occurred_at: datetime,
    payload: dict[str, object],
) -> TicketOperation | None:
    """Validate a supported ticket payload and translate it into an SLA state operation."""
    match event_type:
        case "ticket.created":
            event = _CreatedPayload.model_validate(payload)
            return TicketCreation(
                company_id=company_id, ticket_id=event.ticket_id, status=event.status,
                escalation_level=event.escalation_level, created_at=event.created_at,
                occurred_at=occurred_at, policy=event.sla_policy.model_dump(mode="json"),
                schedule=event.schedule.model_dump(mode="json"),
            )
        case "ticket.status_changed":
            event = _StatusChangedPayload.model_validate(payload)
            return TicketStatusChange(company_id, event.ticket_id, event.new_status, event.changed_at, occurred_at)
        case "ticket.assigned":
            event = _AssignedPayload.model_validate(payload)
            return TicketAssignment(company_id, event.ticket_id, event.operator_id, event.escalation_level, event.assigned_at)
        case "ticket.escalated":
            event = _EscalatedPayload.model_validate(payload)
            return TicketEscalation(company_id, event.ticket_id, event.escalated_at)
        case _:
            return None


async def apply_ticket_event(connection: AsyncConnection, operation: TicketOperation) -> bool:
    """Apply a decoded event, allowing a transition with no state row to be retried."""
    match operation:
        case TicketCreation():
            return await apply_ticket_creation(connection, operation)
        case TicketStatusChange():
            result = await apply_status_change(connection, operation)
            if result is StatusChangeResult.NOT_FOUND:
                raise TicketStateNotReady("ticket state is missing")
            return result is StatusChangeResult.APPLIED
        case TicketAssignment():
            applied = await apply_ticket_assignment(connection, operation)
        case TicketEscalation():
            applied = await apply_ticket_escalation(connection, operation)

    if not applied:
        exists = await connection.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM analytics.ticket_state
                WHERE ticket_id = :ticket_id AND company_id = :company_id
            )
        """), {"ticket_id": operation.ticket_id, "company_id": operation.company_id})
        if not exists:
            raise TicketStateNotReady("ticket state is missing")
    return applied
