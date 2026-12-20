package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"
)

var ErrInvalidEvent = errors.New("realtime: invalid event")
var ErrNotFound = errors.New("realtime: ticket not found")

type Ticket struct {
	QueuedAt                *time.Time
	AssignmentID            *uuid.UUID
	Reserved                bool
	ID, CompanyID, ClientID uuid.UUID
	Number                  int64
	Status, Level           string
	AssignedOperatorID      *uuid.UUID
	CreatedAt               time.Time
	UpdatedAt               time.Time
	Client                  Client
	SLAStatus               *string
}

type Client struct {
	ID                             uuid.UUID
	TelegramUserID, TelegramChatID int64
	Username, FullName             *string
	CreatedAt                      time.Time
}

type Message struct {
	Entities json.RawMessage

	ID, TicketID   uuid.UUID
	SenderType     string
	SenderUserID   *uuid.UUID
	Content        *string
	DeliveryStatus string
	CreatedAt      time.Time
	Attachments    []Attachment
}

type Attachment struct {
	ID                 uuid.UUID
	FileType, FileName string
	FileSizeBytes      int64
}

type Repository interface {
	Ticket(context.Context, uuid.UUID, uuid.UUID) (Ticket, error)
	Message(context.Context, uuid.UUID, uuid.UUID) (Message, error)
}

type Notification struct {
	EventID                      uuid.UUID
	Type                         string
	CompanyID, TicketID          uuid.UUID
	Line, PreviousLine, Audience string
	UserID                       *uuid.UUID
	Payload                      any
}

type Broadcaster interface {
	Publish(context.Context, Notification) error
}
