package tickets

import (
	"context"
	"time"

	"github.com/google/uuid"
)

type Repository interface {
	ManualAllowed() error
	BotAuth(context.Context, string) (BotAuth, error)
	LockIdempotency(context.Context, uuid.UUID, uuid.UUID) error
	GetIdempotency(context.Context, uuid.UUID, uuid.UUID) (*IdempotencyResult, error)
	SaveIdempotency(context.Context, uuid.UUID, uuid.UUID, string, []byte, uuid.UUID) error
	UpsertClient(context.Context, uuid.UUID, ClientInput) (Client, bool, error)
	ClientByTelegramID(context.Context, uuid.UUID, int64) (*Client, error)
	PendingRatingForClient(context.Context, uuid.UUID, uuid.UUID) (*Ticket, error)
	CreateSettings(context.Context, uuid.UUID) (TicketSettings, error)
	ActiveForClient(context.Context, uuid.UUID, uuid.UUID) (*Ticket, error)
	CreateBotTicket(context.Context, Ticket, TicketSettings) (Ticket, error)
	SaveReopen(context.Context, Ticket, time.Time) error
	WithinCompany(context.Context, uuid.UUID, func(Repository) error) error
	ListQueue(context.Context, uuid.UUID, string) ([]Ticket, error)
	Search(context.Context, uuid.UUID, SearchFilter) ([]Ticket, error)
	StatusHistory(context.Context, uuid.UUID, uuid.UUID) ([]StatusChange, error)
	ActiveForOperator(context.Context, uuid.UUID, uuid.UUID) (*Ticket, error)
	ByID(context.Context, uuid.UUID, uuid.UUID) (Ticket, error)
	LockOperator(context.Context, uuid.UUID, uuid.UUID) (Operator, error)
	HasActive(context.Context, uuid.UUID, uuid.UUID) (bool, error)
	LockTicket(context.Context, uuid.UUID, uuid.UUID) (Ticket, error)
	SaveAssignment(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, time.Time) error
	SaveWaiting(context.Context, uuid.UUID, uuid.UUID, time.Time) error
	AddStatusChange(context.Context, StatusChange) error
	Emit(context.Context, IntegrationEvent) error
	SaveEscalation(context.Context, Ticket, uuid.UUID, *string, time.Time) error
	SaveClosure(context.Context, Ticket, uuid.UUID, time.Time) error
	HasRating(context.Context, uuid.UUID) (bool, error)
}
