package messages

import (
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"
)

var (
	ErrValidation   = errors.New("messages: invalid input")
	ErrForbidden    = errors.New("messages: access denied")
	ErrNotFound     = errors.New("messages: not found")
	ErrClosed       = errors.New("messages: ticket closed")
	ErrRatingExists = errors.New("messages: rating exists")
	ErrNotClosed    = errors.New("messages: ticket not closed")
)

type Ticket struct {
	ID, CompanyID, ClientID            uuid.UUID
	Number                             int64
	ChatID                             int64
	Status, Level                      string
	AssignedOperatorID, LastOperatorID *uuid.UUID
	FirstResponseAt                    *time.Time
	FirstMessagePreview                *string
	Cycle                              int
}

type Message struct {
	Entities json.RawMessage

	ID, TicketID      uuid.UUID
	SenderType        string
	SenderUserID      *uuid.UUID
	SenderName        *string
	TelegramMessageID *int64
	Content           *string
	DeliveryStatus    string
	CreatedAt         time.Time
	Attachments       []Attachment
}

type Attachment struct {
	ID, MessageID                uuid.UUID
	FileType, FileName, MIMEType string
	FileSizeBytes                int64
	StorageURL                   string
	TelegramFileID               string
}

type ClientInput struct {
	Type              string             `json:"type"`
	Content           *string            `json:"content"`
	TelegramMessageID int64              `json:"telegram_message_id"`
	Attachments       []ClientAttachment `json:"attachments"`
}

type ClientAttachment struct {
	FileType       string `json:"file_type"`
	TelegramFileID string `json:"telegram_file_id"`
	FileName       string `json:"file_name"`
	MIMEType       string `json:"mime_type"`
	FileSizeBytes  int64  `json:"file_size_bytes"`
}

type ClientResult struct {
	MessageID    uuid.UUID `json:"message_id"`
	TicketID     uuid.UUID `json:"ticket_id"`
	TicketStatus string    `json:"ticket_status"`
	Duplicate    bool      `json:"duplicate"`
	CreatedAt    time.Time `json:"created_at"`
}

type Rating struct {
	TicketID uuid.UUID `json:"ticket_id"`
	Score    int       `json:"score"`
	RatedAt  time.Time `json:"rated_at"`
}

type Upload struct {
	FileName string
	Data     []byte
}
