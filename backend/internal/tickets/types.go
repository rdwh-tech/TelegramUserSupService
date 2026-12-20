package tickets

import (
	"errors"
	"time"

	"github.com/google/uuid"
)

var (
	ErrAccessDenied        = errors.New("tickets: access denied")
	ErrNotFound            = errors.New("tickets: not found")
	ErrValidation          = errors.New("tickets: validation error")
	ErrAlreadyTaken        = errors.New("tickets: already taken")
	ErrActiveExists        = errors.New("tickets: operator has active ticket")
	ErrClientActive        = errors.New("tickets: client has active ticket")
	ErrReopenNotAllowed    = errors.New("tickets: reopen not allowed")
	ErrInvalidServiceToken = errors.New("tickets: invalid service token")
	ErrCompanyInactive     = errors.New("tickets: company inactive")
	ErrTransitionForbidden = errors.New("tickets: status transition forbidden")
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
	QueuedAt            *time.Time
	AssignmentID        *uuid.UUID
	Reserved            bool
	ID                  uuid.UUID
	TicketNumber        int64
	CompanyID           uuid.UUID
	ClientID            uuid.UUID
	Client              Client
	AssignedOperatorID  *uuid.UUID
	LastOperatorID      *uuid.UUID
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
	SLAStatus           *string
	RatingScore         *int16
}

type Operator struct {
	ID        uuid.UUID
	CompanyID *uuid.UUID
	Role      string
	IsBlocked bool
}

type StatusChange struct {
	ID                            uuid.UUID
	TicketID                      uuid.UUID
	OldStatus, NewStatus, Trigger string
	UserID                        uuid.UUID
	CreatedAt                     time.Time
	Comment                       *string
}

type SearchFilter struct {
	archiveLine                    string
	closedBy                       *uuid.UUID
	TicketID, ClientID, OperatorID *uuid.UUID
	Status                         string
	CreatedFrom, CreatedTo         *time.Time
	Limit, Offset                  int
}

type IntegrationEvent struct {
	CompanyID, TicketID uuid.UUID
	Type, RoutingKey    string
	CorrelationID       uuid.UUID
	Payload             []byte
	OccurredAt          time.Time
}

type BotAuth struct {
	CompanyID uuid.UUID
	Active    bool
}

type ClientInput struct {
	FirstName      *string
	FirstNameSet   bool
	TelegramUserID int64
	TelegramChatID int64
	Username       *string
	FullName       *string
}

type CreateInput struct {
	ClientInput
	IdempotencyKey uuid.UUID
}

type BotClientResult struct {
	ClientID       uuid.UUID `json:"client_id"`
	TelegramUserID int64     `json:"telegram_user_id"`
	Created        bool      `json:"created"`
}

type BotTicketContext struct {
	TicketID        uuid.UUID `json:"ticket_id"`
	TicketNumber    int64     `json:"ticket_number"`
	Status          string    `json:"status"`
	EscalationLevel string    `json:"escalation_level"`
	CreatedAt       time.Time `json:"created_at"`
}

type BotPendingRating struct {
	TicketID     uuid.UUID `json:"ticket_id"`
	TicketNumber int64     `json:"ticket_number"`
	ClosedAt     time.Time `json:"closed_at"`
}

type BotClientContext struct {
	ClientID      *uuid.UUID        `json:"client_id"`
	ActiveTicket  *BotTicketContext `json:"active_ticket"`
	PendingRating *BotPendingRating `json:"pending_rating"`
}

type BotTicketResult struct {
	TicketID        uuid.UUID  `json:"ticket_id"`
	TicketNumber    int64      `json:"ticket_number"`
	Status          string     `json:"status"`
	EscalationLevel string     `json:"escalation_level"`
	CreatedAt       *time.Time `json:"created_at,omitempty"`
}

type TicketSettings struct {
	PolicyID                                 uuid.UUID
	PolicyVersion                            int
	FRTL1, TTRL1, ARTL1, FRTL2, TTRL2, ARTL2 *int
	ScheduleVersionID                        uuid.UUID
	Schedule                                 []byte
}

type IdempotencyResult struct {
	RequestHash string
	Response    []byte
}

type ClientActiveError struct {
	TicketID     uuid.UUID
	TicketNumber int64
	Status       string
}

func (e *ClientActiveError) Error() string { return ErrClientActive.Error() }
func (e *ClientActiveError) Unwrap() error { return ErrClientActive }
