package messages

import (
	"context"
	"encoding/json"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
	"io"
	"log/slog"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type Service struct {
	repo        Repository
	log         *slog.Logger
	now         func() time.Time
	store       FileStore
	clientFiles ClientFileSource
}

type FileStore interface {
	Put(context.Context, uuid.UUID, []byte) error
	Open(context.Context, uuid.UUID) (io.ReadCloser, error)
	Remove(context.Context, uuid.UUID) error
}

func (s *Service) SetFileStore(store FileStore)                { s.store = store }
func (s *Service) SetClientFileSource(source ClientFileSource) { s.clientFiles = source }

func NewService(repo Repository, log *slog.Logger) (*Service, error) {
	if repo == nil {
		return nil, ErrValidation
	}
	if log == nil {
		log = slog.Default()
	}
	return &Service{repo: repo, log: log.With("layer", "service", "component", "messages"), now: func() time.Time { return time.Now().UTC() }}, nil
}

func webCompany(p auth.Principal) (uuid.UUID, error) {
	if p.User.CompanyID == nil || p.User.IsBlocked || p.User.Role == auth.RoleUnassignedOperator {
		return uuid.Nil, ErrForbidden
	}
	return *p.User.CompanyID, nil
}

func canRead(p auth.Principal, ticket Ticket) bool {
	if p.User.Role == auth.RoleAdmin {
		return true
	}
	if ticket.Status == "closed" {
		// Match the archive scope after closing clears the active assignment.
		return (ticket.Level == "l1" && p.User.Role == auth.RoleOperatorL1 &&
			ticket.LastOperatorID != nil && *ticket.LastOperatorID == p.User.ID) ||
			(ticket.Level == "l2" && p.User.Role == auth.RoleOperatorL2)
	}
	return ticket.AssignedOperatorID != nil && *ticket.AssignedOperatorID == p.User.ID &&
		string(p.User.Role) == "operator_"+ticket.Level
}

func (s *Service) List(ctx context.Context, p auth.Principal, ticketID uuid.UUID) ([]Message, error) {
	companyID, err := webCompany(p)
	if err != nil {
		return nil, err
	}
	if ticketID == uuid.Nil {
		return nil, ErrValidation
	}
	var result []Message
	err = s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		t, e := r.Ticket(ctx, companyID, ticketID, false)
		if e != nil {
			return e
		}
		if !canRead(p, t) {
			return ErrForbidden
		}
		result, e = r.List(ctx, companyID, ticketID)
		return e
	})
	if err != nil {
		return nil, err
	}
	s.log.Debug("ticket messages listed", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID, "count", len(result))
	return result, nil
}

func normalizeText(value *string, required bool) (*string, error) {
	if value == nil {
		if required {
			return nil, ErrValidation
		}
		return nil, nil
	}
	trimmed := strings.TrimSpace(*value)
	if (required && trimmed == "") || utf8.RuneCountInString(trimmed) > 4000 {
		return nil, ErrValidation
	}
	if trimmed == "" {
		return nil, nil
	}
	return &trimmed, nil
}

func (s *Service) SendOperator(ctx context.Context, p auth.Principal, ticketID uuid.UUID, content *string) (Message, error) {
	return s.SendOperatorWithFiles(ctx, p, ticketID, content, nil, "plain")
}

func (s *Service) SendOperatorWithFiles(ctx context.Context, p auth.Principal, ticketID uuid.UUID, content *string, uploads []Upload, format string) (Message, error) {
	companyID, err := webCompany(p)
	if err != nil {
		return Message{}, err
	}
	if ticketID == uuid.Nil {
		return Message{}, ErrValidation
	}
	var source string
	if content != nil {
		source = *content
	}
	doc, err := richtext.Parse(source, format, 4000)
	if err != nil {
		return Message{}, err
	}
	var text *string
	if strings.TrimSpace(doc.Text) != "" {
		text = &doc.Text
	} else if len(uploads) == 0 || doc.Text != "" {
		return Message{}, ErrValidation
	}
	if len(uploads) > 5 || (len(uploads) > 0 && s.store == nil) {
		return Message{}, ErrValidation
	}
	files := make([]Attachment, 0, len(uploads))
	for _, upload := range uploads {
		a, e := validateUpload(upload)
		if e != nil {
			return Message{}, e
		}
		files = append(files, a)
	}
	if p.User.Role != auth.RoleOperatorL1 && p.User.Role != auth.RoleOperatorL2 {
		return Message{}, ErrForbidden
	}
	now := s.now()
	var result Message
	stored := make([]uuid.UUID, 0, len(files))
	for i, file := range files {
		if err = s.store.Put(ctx, file.ID, uploads[i].Data); err != nil {
			s.cleanupFiles(context.Background(), stored)
			return Message{}, err
		}
		stored = append(stored, file.ID)
	}
	err = s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		t, e := r.Ticket(ctx, companyID, ticketID, true)
		if e != nil {
			return e
		}
		if !canRead(p, t) || (t.Status != "in_progress" && t.Status != "waiting_client") {
			return ErrForbidden
		}
		result = Message{ID: uuid.New(), TicketID: ticketID, SenderType: "operator", SenderUserID: &p.User.ID,
			Content: text, Entities: doc.JSON(), DeliveryStatus: "pending", CreatedAt: now, Attachments: files}
		if e = r.Create(ctx, result); e != nil {
			return e
		}
		for i := range result.Attachments {
			result.Attachments[i].MessageID = result.ID
		}
		if e = r.CreateAttachments(ctx, result.Attachments); e != nil {
			return e
		}
		first := t.FirstResponseAt == nil && text != nil
		if text != nil {
			if e = r.RecordFirstResponse(ctx, t, now); e != nil {
				return e
			}
		}
		if e = s.emit(ctx, r, t, "message.created", "analytics.message.created", now, map[string]any{
			"message_id": result.ID, "ticket_id": ticketID, "sender_type": "operator", "sender_user_id": p.User.ID,
			"has_text": text != nil, "has_attachments": len(files) > 0, "is_first_operator_response": first,
			"escalation_level": t.Level, "created_at": now,
		}); e != nil {
			return e
		}
		botFiles := make([]map[string]any, 0, len(files))
		for _, a := range result.Attachments {
			botFiles = append(botFiles, map[string]any{
				"attachment_id": a.ID, "file_type": a.FileType, "file_name": a.FileName, "mime_type": a.MIMEType,
				"file_size_bytes": a.FileSizeBytes, "download_path": "/internal/bot/v1/attachments/" + a.ID.String() + "/file",
			})
		}
		return s.emit(ctx, r, t, "message.operator", "bot."+companyID.String()+".message.operator", now, map[string]any{
			"message_id": result.ID, "ticket_id": ticketID, "ticket_number": t.Number, "telegram_chat_id": t.ChatID,
			"content": text, "entities": result.Entities, "attachments": botFiles, "created_at": now,
		})
	})
	if err != nil {
		s.cleanupFiles(context.Background(), stored)
		return Message{}, err
	}
	s.log.Info("operator message created", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID, "message_id", result.ID)
	return result, nil
}

func (s *Service) CreateClient(ctx context.Context, companyID, ticketID uuid.UUID, in ClientInput) (ClientResult, error) {
	if companyID == uuid.Nil || ticketID == uuid.Nil || in.TelegramMessageID <= 0 {
		return ClientResult{}, ErrValidation
	}
	text, err := normalizeText(in.Content, in.Type == "text")
	if err != nil {
		return ClientResult{}, err
	}
	if in.Type == "text" && len(in.Attachments) != 0 {
		return ClientResult{}, ErrValidation
	}
	if in.Type != "text" && (in.Type != "photo" && in.Type != "document" || len(in.Attachments) != 1) {
		return ClientResult{}, ErrValidation
	}
	var file *Attachment
	committed := false
	if in.Type != "text" {
		meta := in.Attachments[0]
		if meta.FileType != in.Type || meta.TelegramFileID == "" || len(meta.TelegramFileID) > 255 || meta.FileSizeBytes <= 0 || meta.FileSizeBytes > 20<<20 || s.store == nil || s.clientFiles == nil {
			return ClientResult{}, ErrValidation
		}
		var prior *Message
		var current Ticket
		err = s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
			var e error
			current, e = r.Ticket(ctx, companyID, ticketID, false)
			if e != nil {
				return e
			}
			prior, e = r.ByTelegramID(ctx, ticketID, in.TelegramMessageID)
			return e
		})
		if err != nil {
			return ClientResult{}, err
		}
		if prior != nil {
			return ClientResult{MessageID: prior.ID, TicketID: ticketID, TicketStatus: current.Status, Duplicate: true, CreatedAt: prior.CreatedAt}, nil
		}
		if current.Status == "closed" {
			return ClientResult{}, ErrClosed
		}
		data, e := s.clientFiles.Download(ctx, companyID, meta.TelegramFileID)
		if e != nil {
			return ClientResult{}, e
		}
		prepared, e := validateUpload(Upload{FileName: meta.FileName, Data: data})
		if e != nil || prepared.FileType != meta.FileType || prepared.MIMEType != meta.MIMEType || prepared.FileSizeBytes != meta.FileSizeBytes {
			return ClientResult{}, ErrValidation
		}
		if e = s.store.Put(ctx, prepared.ID, data); e != nil {
			return ClientResult{}, e
		}
		prepared.TelegramFileID = meta.TelegramFileID
		file = &prepared
		defer func() {
			if !committed {
				s.cleanupFiles(context.Background(), []uuid.UUID{file.ID})
			}
		}()
	}
	now := s.now()
	var result ClientResult
	err = s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		t, e := r.Ticket(ctx, companyID, ticketID, true)
		if e != nil {
			return e
		}
		prior, e := r.ByTelegramID(ctx, ticketID, in.TelegramMessageID)
		if e != nil {
			return e
		}
		if prior != nil {
			result = ClientResult{MessageID: prior.ID, TicketID: ticketID, TicketStatus: t.Status, Duplicate: true, CreatedAt: prior.CreatedAt}
			return nil
		}
		var files []Attachment
		if file != nil {
			files = append(files, *file)
		}
		return s.persistClient(ctx, r, t, text, in.Type, &in.TelegramMessageID, files, now, &result)
	})
	if err != nil {
		return ClientResult{}, err
	}
	committed = !result.Duplicate
	s.log.Info("client message handled", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID, "duplicate", result.Duplicate)
	return result, nil
}

func (s *Service) Rate(ctx context.Context, companyID, ticketID uuid.UUID, score int, comment *string) (Rating, error) {
	if companyID == uuid.Nil || ticketID == uuid.Nil || score < 1 || score > 5 {
		return Rating{}, ErrValidation
	}
	comment, err := normalizeText(comment, false)
	if err != nil {
		return Rating{}, err
	}
	result := Rating{TicketID: ticketID, Score: score, RatedAt: s.now()}
	err = s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		t, e := r.Ticket(ctx, companyID, ticketID, true)
		if e != nil {
			return e
		}
		if t.Status != "closed" {
			return ErrNotClosed
		}
		if e = r.CreateRating(ctx, result, comment); e != nil {
			return e
		}
		return s.emit(ctx, r, t, "ticket.rated", "analytics.ticket.rated", result.RatedAt, map[string]any{
			"ticket_id": ticketID, "score": score, "handled_by_operator_id": t.LastOperatorID, "rated_at": result.RatedAt,
		})
	})
	if err != nil {
		return Rating{}, err
	}
	s.log.Info("ticket rated", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID)
	return result, nil
}

func (s *Service) Delivery(ctx context.Context, companyID, messageID uuid.UUID, delivered bool, telegramMessageID *int64, errorCode *string) error {
	if companyID == uuid.Nil || messageID == uuid.Nil || (telegramMessageID != nil && *telegramMessageID <= 0) {
		return ErrValidation
	}
	if !delivered {
		if errorCode == nil {
			return ErrValidation
		}
		switch *errorCode {
		case "BOT_BLOCKED_BY_USER", "CHAT_NOT_FOUND", "FILE_DOWNLOAD_FAILED", "TELEGRAM_ERROR":
		default:
			return ErrValidation
		}
	}
	return s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		msg, e := r.MessageForDelivery(ctx, companyID, messageID)
		if e != nil {
			return e
		}
		if msg.SenderType != "operator" {
			return ErrForbidden
		}
		if msg.DeliveryStatus != "pending" {
			return nil
		}
		status := "failed"
		if delivered {
			status, errorCode = "delivered", nil
		}
		at := s.now()
		if e = r.RecordDelivery(ctx, messageID, status, telegramMessageID, errorCode, at); e != nil {
			return e
		}
		if e = s.emit(ctx, r, Ticket{ID: msg.TicketID, CompanyID: companyID}, "message.delivery_updated", "realtime.message.delivery_updated", at,
			map[string]any{"ticket_id": msg.TicketID, "message_id": messageID, "delivery_status": status, "updated_at": at}); e != nil {
			return e
		}
		s.log.Info("message delivery recorded", "request_id", requestctx.RequestID(ctx), "message_id", messageID, "status", status)
		return nil
	})
}

func (s *Service) emit(ctx context.Context, r Repository, t Ticket, kind, routing string, at time.Time, payload any) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	correlation, err := uuid.Parse(requestctx.RequestID(ctx))
	if err != nil {
		correlation = uuid.New()
	}
	return r.Emit(ctx, Event{CompanyID: t.CompanyID, TicketID: t.ID, Type: kind, RoutingKey: routing,
		CorrelationID: correlation, Payload: data, OccurredAt: at})
}

// CreateDirect shares preview, waiting-client transition and outbox with Telegram.
func (s *Service) CreateDirect(ctx context.Context, companyID, clientID, ticketID uuid.UUID, body string, files []Attachment) (ClientResult, error) {
	var result ClientResult
	text, err := normalizeText(&body, len(files) == 0)
	if err != nil {
		return result, err
	}
	kind := "text"
	if len(files) > 0 {
		kind = files[0].FileType
	}
	err = s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		t, e := r.Ticket(ctx, companyID, ticketID, true)
		if e != nil {
			return e
		}
		if t.ClientID != clientID {
			return ErrNotFound
		}
		return s.persistClient(ctx, r, t, text, kind, nil, files, s.now(), &result)
	})
	return result, err
}
func (s *Service) persistClient(ctx context.Context, r Repository, t Ticket, text *string, kind string, telegramID *int64, files []Attachment, now time.Time, result *ClientResult) error {
	ticketID := t.ID
	var e error
	if t.Status == "closed" {
		return ErrClosed
	}
	msg := Message{ID: uuid.New(), TicketID: ticketID, SenderType: "client", TelegramMessageID: telegramID,
		Content: text, DeliveryStatus: "delivered", CreatedAt: now}
	if e = r.Create(ctx, msg); e != nil {
		return e
	}

	if len(files) > 0 {
		for i := range files {
			files[i].MessageID = msg.ID
		}
		if e = r.CreateAttachments(ctx, files); e != nil {
			return e
		}
	}
	if t.FirstMessagePreview == nil {
		previewText := "[" + kind + "]"
		if text != nil {
			previewText = *text
		}
		preview := []rune(previewText)
		if len(preview) > 500 {
			preview = preview[:500]
		}
		if e = r.UpdatePreview(ctx, t, string(preview), now); e != nil {
			return e
		}
	}
	if t.Status == "waiting_client" {
		if e = r.RecordClientReply(ctx, t, now); e != nil {
			return e
		}
		if e = r.RecordStatus(ctx, ticketID, "waiting_client", "in_progress", now); e != nil {
			return e
		}
		if e = s.emit(ctx, r, t, "ticket.status_changed", "analytics.ticket.status_changed", now, map[string]any{
			"ticket_id": ticketID, "old_status": "waiting_client", "new_status": "in_progress", "trigger_type": "client_message",
			"changed_by_user_id": nil, "escalation_level": t.Level, "assigned_operator_id": t.AssignedOperatorID, "changed_at": now,
		}); e != nil {
			return e
		}
		t.Status = "in_progress"
	}
	if e = s.emit(ctx, r, t, "message.created", "analytics.message.created", now, map[string]any{
		"message_id": msg.ID, "ticket_id": ticketID, "sender_type": "client", "sender_user_id": nil,
		"has_text": text != nil, "has_attachments": len(files) > 0, "is_first_operator_response": false,
		"escalation_level": t.Level, "created_at": now,
	}); e != nil {
		return e
	}
	*result = ClientResult{MessageID: msg.ID, TicketID: ticketID, TicketStatus: t.Status, CreatedAt: now}
	return nil
}
