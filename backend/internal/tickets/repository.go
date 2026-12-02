package tickets

import (
	"context"

	"github.com/google/uuid"
)

type Repository interface {
	WithinCompany(context.Context, uuid.UUID, func(Repository) error) error
	ListQueue(context.Context, uuid.UUID, string) ([]Ticket, error)
	ActiveForOperator(context.Context, uuid.UUID, uuid.UUID) (*Ticket, error)
	ByID(context.Context, uuid.UUID, uuid.UUID) (Ticket, error)
}
