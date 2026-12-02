package tickets

import (
	"context"
	"time"

	"github.com/google/uuid"
)

type Repository interface {
	WithinCompany(context.Context, uuid.UUID, func(Repository) error) error
	ListQueue(context.Context, uuid.UUID, string) ([]Ticket, error)
	ActiveForOperator(context.Context, uuid.UUID, uuid.UUID) (*Ticket, error)
	ByID(context.Context, uuid.UUID, uuid.UUID) (Ticket, error)
	LockOperator(context.Context, uuid.UUID, uuid.UUID) (Operator, error)
	HasActive(context.Context, uuid.UUID, uuid.UUID) (bool, error)
	LockTicket(context.Context, uuid.UUID, uuid.UUID) (Ticket, error)
	SaveAssignment(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, time.Time) error
	AddStatusChange(context.Context, StatusChange) error
	Emit(context.Context, IntegrationEvent) error
	SaveEscalation(context.Context, Ticket, uuid.UUID, *string, time.Time) error
	SaveClosure(context.Context, Ticket, uuid.UUID, time.Time) error
	HasRating(context.Context, uuid.UUID) (bool, error)
}
