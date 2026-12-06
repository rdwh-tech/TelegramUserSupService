package messages

import (
	"context"
	"time"

	"github.com/google/uuid"
)

type Event struct {
	CompanyID, TicketID uuid.UUID
	Type, RoutingKey    string
	CorrelationID       uuid.UUID
	Payload             []byte
	OccurredAt          time.Time
}

type Repository interface {
	WithinCompany(context.Context, uuid.UUID, func(Repository) error) error
	Ticket(context.Context, uuid.UUID, uuid.UUID, bool) (Ticket, error)
	List(context.Context, uuid.UUID, uuid.UUID) ([]Message, error)
	ByTelegramID(context.Context, uuid.UUID, int64) (*Message, error)
	Create(context.Context, Message) error
	CreateAttachments(context.Context, []Attachment) error
	Attachment(context.Context, uuid.UUID, uuid.UUID) (Attachment, Ticket, error)
	UpdatePreview(context.Context, Ticket, string, time.Time) error
	RecordClientReply(context.Context, Ticket, time.Time) error
	RecordFirstResponse(context.Context, Ticket, time.Time) error
	RecordStatus(context.Context, uuid.UUID, string, string, time.Time) error
	MessageForDelivery(context.Context, uuid.UUID, uuid.UUID) (Message, error)
	RecordDelivery(context.Context, uuid.UUID, string, *int64, *string, time.Time) error
	CreateRating(context.Context, Rating, *string) error
	Emit(context.Context, Event) error
}
