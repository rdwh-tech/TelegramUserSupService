package broadcasts

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"
)

var (
	ErrValidation = errors.New("broadcast: invalid input")
	ErrForbidden  = errors.New("broadcast: access denied")
	ErrNotFound   = errors.New("broadcast: campaign not found")
	ErrConflict   = errors.New("broadcast: idempotency key reused")
)

type Campaign struct {
	Entities json.RawMessage
	Source   *string

	ID, CompanyID, CreatedByUserID, RequestKey uuid.UUID
	MessageText                                string
	Status                                     string
	TotalRecipients, SentCount, FailedCount    int
	StartedAt, CreatedAt                       time.Time
	CompletedAt                                *time.Time
}

type Recipient struct {
	ClientID       uuid.UUID `json:"client_id"`
	TelegramChatID int64     `json:"telegram_chat_id"`
}

type RecipientPage struct {
	Items      []Recipient `json:"items"`
	NextCursor *string     `json:"next_cursor"`
}

type Event struct {
	CompanyID, CampaignID, CorrelationID uuid.UUID
	Payload                              []byte
	OccurredAt                           time.Time
}

type Repository interface {
	WithinCompany(context.Context, uuid.UUID, func(Repository) error) error
	Create(context.Context, Campaign) (bool, error)
	ByRequestKey(context.Context, uuid.UUID, uuid.UUID) (Campaign, error)
	Campaign(context.Context, uuid.UUID, uuid.UUID, bool) (Campaign, error)
	SnapshotRecipients(context.Context, uuid.UUID, uuid.UUID) (int, error)
	SetTotal(context.Context, uuid.UUID, uuid.UUID, int) error
	EmitRequested(context.Context, Event) error
	Recipients(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, int) ([]Recipient, error)
	SaveProgress(context.Context, uuid.UUID, uuid.UUID, int, int, *time.Time) error
}
