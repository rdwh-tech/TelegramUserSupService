package tickets

import (
	"errors"
	"time"

	"github.com/google/uuid"
)

var (
	ErrAccessDenied = errors.New("tickets: access denied")
	ErrNotFound     = errors.New("tickets: not found")
	ErrValidation   = errors.New("tickets: validation error")
	ErrAlreadyTaken = errors.New("tickets: already taken")
	ErrActiveExists = errors.New("tickets: operator has active ticket")
)

type Client struct {
	ID             uuid.UUID
	CompanyID      uuid.UUID
	TelegramUserID int64
	TelegramChatID int64
	Username       *string
	FullName       *string
	CreatedAt      time.Time
}

type Ticket struct {
	ID                  uuid.UUID
	TicketNumber        int64
	CompanyID           uuid.UUID
	ClientID            uuid.UUID
	Client              Client
	AssignedOperatorID  *uuid.UUID
	SLAPolicyID         uuid.UUID
	Status              string
	EscalationLevel     string
	FirstMessagePreview *string
	EscalationReason    *string
	EscalatedByUserID   *uuid.UUID
	EscalatedAt         *time.Time
	FirstResponseAt     *time.Time
	ClosedAt            *time.Time
	CreatedAt           time.Time
	UpdatedAt           time.Time
	CurrentCycleNumber  int
}

type Operator struct {
	ID        uuid.UUID
	CompanyID *uuid.UUID
	Role      string
	IsBlocked bool
}

type StatusChange struct {
	TicketID                      uuid.UUID
	OldStatus, NewStatus, Trigger string
	UserID                        uuid.UUID
	CreatedAt                     time.Time
	Comment                       *string
}

type IntegrationEvent struct {
	CompanyID, TicketID uuid.UUID
	Type, RoutingKey    string
	CorrelationID       uuid.UUID
	Payload             []byte
	OccurredAt          time.Time
}
