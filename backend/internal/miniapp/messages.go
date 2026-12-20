package miniapp

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/storage"
	"gorm.io/datatypes"
	"gorm.io/gorm"
	"io"
	"time"
	"unicode/utf8"
)

type File struct {
	ID            uuid.UUID `json:"id"`
	MessageID     uuid.UUID `json:"-"`
	FileName      string    `json:"fileName"`
	FileSizeBytes int64     `json:"fileSizeBytes"`
	FileType      string    `json:"fileType"`
	MimeType      string    `json:"mimeType"`
}
type Message struct {
	ID          uuid.UUID      `json:"id"`
	TicketID    uuid.UUID      `json:"ticketId"`
	Seq         int64          `json:"seq"`
	Sender      string         `json:"sender"`
	Text        string         `json:"text"`
	Entities    datatypes.JSON `json:"entities"`
	Attachments []File         `json:"attachments" gorm:"-"`
	CreatedAt   time.Time      `json:"createdAt"`
}

func (s *Service) SetStorage(store *storage.Local) { s.files = store }
func visible(tx *gorm.DB, id uuid.UUID) *gorm.DB {
	return tx.Table("ticket_messages").Where("ticket_id=? AND sender_type IN ('client','operator')", id)
}
func project(q, tx *gorm.DB) ([]Message, error) {
	rows := []Message{}
	if err := q.Select("id,ticket_id,dialog_seq AS seq,sender_type AS sender,coalesce(content,'') AS text,coalesce(entities,'[]') AS entities,created_at").Scan(&rows).Error; err != nil {
		return nil, err
	}
	if len(rows) == 0 {
		return rows, nil
	}
	ids := make([]uuid.UUID, len(rows))
	index := map[uuid.UUID]*Message{}
	for i := range rows {
		ids[i] = rows[i].ID
		rows[i].Attachments = []File{}
		index[ids[i]] = &rows[i]
	}
	var files []File
	if e := tx.Table("message_attachments").Select("id,message_id,file_name,file_size_bytes,file_type,mime_type").Where("message_id IN ?", ids).Order("id").Scan(&files).Error; e != nil {
		return nil, e
	}
	for _, f := range files {
		m := index[f.MessageID]
		m.Attachments = append(m.Attachments, f)
	}
	return rows, nil
}
func (s *Service) Send(ctx context.Context, p ClientPrincipal, c Command, text string, uploads []messages.Upload) (json.RawMessage, error) {
	if len(uploads) > 5 || !utf8.ValidString(text) || utf8.RuneCountInString(text) > 4000 {
		return nil, Invalid
	}
	var files []messages.Attachment
	payload := []any{text}
	for _, u := range uploads {
		a, e := messages.ValidateDirect(u)
		if e != nil {
			return nil, Invalid
		}
		files = append(files, a)
		payload = append(payload, u.FileName, sha256.Sum256(u.Data))
	}
	keep := false
	for i, a := range files {
		if s.files == nil {
			return nil, errors.New("storage unavailable")
		}
		defer func(id uuid.UUID) { _ = s.files.Finish(id, keep) }(a.ID)
		if e := s.files.Stage(ctx, a.ID, uploads[i].Data); e != nil {
			return nil, e
		}
	}
	out, replayed, err := s.command(ctx, p, c, "message", payload, func(tx *gorm.DB, t Ticket) (any, error) {
		if t.Status == "closed" {
			return nil, Closed
		}
		repo, e := messages.NewPostgresRepository(tx, nil)
		if e != nil {
			return nil, e
		}
		svc, e := messages.NewService(repo, nil)
		if e != nil {
			return nil, e
		}
		result, e := svc.CreateDirect(ctx, p.CompanyID, p.ClientID, c.ID, text, files)
		if errors.Is(e, messages.ErrValidation) {
			return nil, Invalid
		}
		if e != nil {
			return nil, e
		}
		rows, e := project(visible(tx, c.ID).Where("id=?", result.MessageID), tx)
		if e != nil {
			return nil, e
		}
		if len(rows) != 1 {
			return nil, NotFound
		}
		return rows[0], nil
	})
	keep = err == nil && !replayed
	return out, err
}
func (s *Service) Download(ctx context.Context, p ClientPrincipal, id uuid.UUID) (string, io.ReadCloser, error) {
	var f File
	e := database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error {
		return tx.Raw(`SELECT a.id,a.file_name FROM message_attachments a JOIN ticket_messages m ON m.id=a.message_id JOIN tickets t ON t.id=m.ticket_id
 WHERE t.company_id=? AND t.client_id=? AND a.id=? AND m.sender_type IN ('client','operator')`, p.CompanyID, p.ClientID, id).Scan(&f).Error
	})
	if e != nil {
		return "", nil, e
	}
	if f.ID == uuid.Nil || s.files == nil {
		return "", nil, NotFound
	}
	reader, e := s.files.Open(ctx, id)
	if e != nil {
		return "", nil, NotFound
	}
	return f.FileName, reader, nil
}
