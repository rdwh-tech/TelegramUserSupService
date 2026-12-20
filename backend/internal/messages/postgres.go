package messages

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"gorm.io/datatypes"
	"log/slog"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/outbox"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

type PostgresRepository struct {
	db     *gorm.DB
	log    *slog.Logger
	outbox *outbox.Store
}

func NewPostgresRepository(db *gorm.DB, log *slog.Logger) (*PostgresRepository, error) {
	if db == nil {
		return nil, errors.New("messages repository: nil database")
	}
	if log == nil {
		log = slog.Default()
	}
	store, err := outbox.NewStore(db)
	if err != nil {
		return nil, err
	}
	return &PostgresRepository{db: db, log: log.With("layer", "repository", "component", "messages"), outbox: store}, nil
}

func (r *PostgresRepository) failure(ctx context.Context, action string, err error) error {
	r.log.Error("message query failed", "request_id", requestctx.RequestID(ctx), "action", action, "error", err)
	return fmt.Errorf("messages repository: %s: %w", action, err)
}

func (r *PostgresRepository) WithinCompany(ctx context.Context, companyID uuid.UUID, fn func(Repository) error) error {
	return database.WithinCompany(ctx, r.db, companyID, func(tx *gorm.DB) error {
		return fn(&PostgresRepository{db: tx, log: r.log, outbox: r.outbox})
	})
}

func (r *PostgresRepository) Ticket(ctx context.Context, companyID, ticketID uuid.UUID, lock bool) (Ticket, error) {
	query := r.db.WithContext(ctx).Table("tickets AS t").Select(`t.id, t.company_id, t.client_id, t.ticket_number AS number,
		c.telegram_chat_id AS chat_id, t.status, t.escalation_level AS level, t.assigned_operator_id,
		t.last_operator_id, t.first_response_at, t.first_message_preview, t.current_cycle_number AS cycle`).
		Joins("JOIN clients c ON c.id = t.client_id AND c.company_id = t.company_id").Where("t.company_id = ? AND t.id = ?", companyID, ticketID)
	if lock {
		query = query.Clauses(clause.Locking{Strength: "UPDATE", Table: clause.Table{Name: "t"}})
	}
	var result Ticket
	err := query.Take(&result).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Ticket{}, ErrNotFound
	}
	if err != nil {
		return Ticket{}, r.failure(ctx, "load ticket", err)
	}
	return result, nil
}

func mapMessage(row models.TicketMessage) Message {
	result := Message{ID: row.ID, TicketID: row.TicketID, SenderType: string(row.SenderType), SenderUserID: row.SenderUserID,
		TelegramMessageID: row.TelegramMessageID, Content: row.Content, Entities: json.RawMessage(row.Entities), DeliveryStatus: string(row.DeliveryStatus), CreatedAt: row.CreatedAt,
		Attachments: make([]Attachment, 0, len(row.Attachments))}
	for _, a := range row.Attachments {
		name, location := "", ""
		if a.FileName != nil {
			name = *a.FileName
		}
		if a.StorageURL != nil {
			location = *a.StorageURL
		}
		result.Attachments = append(result.Attachments, Attachment{ID: a.ID, MessageID: a.MessageID, FileType: string(a.FileType),
			FileName: name, MIMEType: a.MimeType, FileSizeBytes: a.FileSizeBytes, StorageURL: location})
	}
	return result
}

func (r *PostgresRepository) List(ctx context.Context, companyID, ticketID uuid.UUID) ([]Message, error) {
	var rows []models.TicketMessage
	err := r.db.WithContext(ctx).Table("ticket_messages AS m").Select("m.*").
		Joins("JOIN tickets t ON t.id = m.ticket_id").Where("t.company_id = ? AND m.ticket_id = ?", companyID, ticketID).
		Order("m.created_at ASC, m.id ASC").Find(&rows).Error
	if err != nil {
		return nil, r.failure(ctx, "list messages", err)
	}
	result := make([]Message, 0, len(rows))
	if len(rows) == 0 {
		return result, nil
	}
	ids := make([]uuid.UUID, 0, len(rows))
	for _, row := range rows {
		ids = append(ids, row.ID)
	}
	var attachments []models.MessageAttachment
	if err = r.db.WithContext(ctx).Where("message_id IN ?", ids).Order("id ASC").Find(&attachments).Error; err != nil {
		return nil, r.failure(ctx, "list attachments", err)
	}
	byMessage := make(map[uuid.UUID][]models.MessageAttachment, len(rows))
	for _, attachment := range attachments {
		byMessage[attachment.MessageID] = append(byMessage[attachment.MessageID], attachment)
	}
	for _, row := range rows {
		row.Attachments = byMessage[row.ID]
		result = append(result, mapMessage(row))
	}
	return result, nil
}

func (r *PostgresRepository) ByTelegramID(ctx context.Context, ticketID uuid.UUID, telegramID int64) (*Message, error) {
	var row models.TicketMessage
	err := r.db.WithContext(ctx).Where("ticket_id = ? AND telegram_message_id = ?", ticketID, telegramID).Take(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return nil, nil
	}
	if err != nil {
		return nil, r.failure(ctx, "find Telegram message", err)
	}
	msg := mapMessage(row)
	return &msg, nil
}

func (r *PostgresRepository) Create(ctx context.Context, msg Message) error {
	row := models.TicketMessage{ID: msg.ID, TicketID: msg.TicketID, SenderType: models.MessageSenderType(msg.SenderType),
		SenderUserID: msg.SenderUserID, TelegramMessageID: msg.TelegramMessageID, Content: msg.Content, Entities: datatypes.JSON(msg.Entities),
		DeliveryStatus: models.MessageDeliveryStatus(msg.DeliveryStatus), CreatedAt: msg.CreatedAt}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.failure(ctx, "create message", err)
	}
	return nil
}

func (r *PostgresRepository) CreateAttachments(ctx context.Context, items []Attachment) error {
	for _, a := range items {
		name, location := a.FileName, a.StorageURL
		row := models.MessageAttachment{ID: a.ID, MessageID: a.MessageID, FileType: models.AttachmentFileType(a.FileType),
			FileName: &name, FileSizeBytes: a.FileSizeBytes, MimeType: a.MIMEType, StorageURL: &location}
		if a.TelegramFileID != "" {
			row.TelegramFileID = &a.TelegramFileID
		}
		if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
			return r.failure(ctx, "create attachment", err)
		}
	}
	return nil
}

func (r *PostgresRepository) Attachment(ctx context.Context, companyID, attachmentID uuid.UUID) (Attachment, Ticket, error) {
	var row models.MessageAttachment
	err := r.db.WithContext(ctx).Table("message_attachments AS a").Select("a.*").
		Joins("JOIN ticket_messages m ON m.id = a.message_id").Joins("JOIN tickets t ON t.id = m.ticket_id").
		Where("t.company_id = ? AND a.id = ?", companyID, attachmentID).Take(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Attachment{}, Ticket{}, ErrNotFound
	}
	if err != nil {
		return Attachment{}, Ticket{}, r.failure(ctx, "load attachment", err)
	}
	var lookup struct{ TicketID uuid.UUID }
	if err = r.db.WithContext(ctx).Table("ticket_messages").Select("ticket_id").Where("id = ?", row.MessageID).Take(&lookup).Error; err != nil {
		return Attachment{}, Ticket{}, r.failure(ctx, "load attachment ticket", err)
	}
	ticket, err := r.Ticket(ctx, companyID, lookup.TicketID, false)
	if err != nil {
		return Attachment{}, Ticket{}, err
	}
	name, location := "", ""
	if row.FileName != nil {
		name = *row.FileName
	}
	if row.StorageURL != nil {
		location = *row.StorageURL
	}
	return Attachment{ID: row.ID, MessageID: row.MessageID, FileType: string(row.FileType), FileName: name,
		MIMEType: row.MimeType, FileSizeBytes: row.FileSizeBytes, StorageURL: location}, ticket, nil
}

func (r *PostgresRepository) UpdatePreview(ctx context.Context, t Ticket, preview string, at time.Time) error {
	res := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND id = ? AND first_message_preview IS NULL", t.CompanyID, t.ID).
		Updates(map[string]any{"first_message_preview": preview, "updated_at": at})
	if res.Error != nil {
		return r.failure(ctx, "update preview", res.Error)
	}
	return nil
}

func (r *PostgresRepository) RecordClientReply(ctx context.Context, t Ticket, at time.Time) error {
	res := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND id = ? AND status = 'waiting_client'", t.CompanyID, t.ID).
		Updates(map[string]any{"status": models.TicketStatusInProgress, "updated_at": at})
	if res.Error != nil {
		return r.failure(ctx, "record client reply", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrNotFound
	}
	return nil
}

func (r *PostgresRepository) RecordFirstResponse(ctx context.Context, t Ticket, at time.Time) error {
	res := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND id = ? AND first_response_at IS NULL", t.CompanyID, t.ID).
		Update("first_response_at", at)
	if res.Error != nil {
		return r.failure(ctx, "record first response", res.Error)
	}
	cycle := r.db.WithContext(ctx).Model(&models.TicketCycle{}).Where("ticket_id = ? AND cycle_number = ? AND first_response_at IS NULL", t.ID, t.Cycle).
		Update("first_response_at", at)
	if cycle.Error != nil {
		return r.failure(ctx, "record cycle response", cycle.Error)
	}
	return nil
}

func (r *PostgresRepository) RecordStatus(ctx context.Context, ticketID uuid.UUID, old, next string, at time.Time) error {
	row := models.TicketStatusHistory{ID: uuid.New(), TicketID: ticketID, OldStatus: ptr(models.TicketStatus(old)),
		NewStatus: models.TicketStatus(next), TriggerType: models.StatusTriggerType("client_message"), CreatedAt: at}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.failure(ctx, "record status", err)
	}
	return nil
}

func ptr[T any](v T) *T { return &v }

func (r *PostgresRepository) MessageForDelivery(ctx context.Context, companyID, messageID uuid.UUID) (Message, error) {
	var row models.TicketMessage
	err := r.db.WithContext(ctx).Table("ticket_messages AS m").Select("m.*").Joins("JOIN tickets t ON t.id = m.ticket_id").
		Where("t.company_id = ? AND m.id = ?", companyID, messageID).
		Clauses(clause.Locking{Strength: "UPDATE", Table: clause.Table{Name: "m"}}).Take(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Message{}, ErrNotFound
	}
	if err != nil {
		return Message{}, r.failure(ctx, "load delivery message", err)
	}
	return mapMessage(row), nil
}

func (r *PostgresRepository) RecordDelivery(ctx context.Context, messageID uuid.UUID, status string, telegramID *int64, code *string, at time.Time) error {
	res := r.db.WithContext(ctx).Model(&models.TicketMessage{}).Where("id = ? AND delivery_status = 'pending'", messageID).
		Updates(map[string]any{"delivery_status": models.MessageDeliveryStatus(status), "telegram_message_id": telegramID,
			"delivery_error": code, "delivery_updated_at": at})
	if res.Error != nil {
		return r.failure(ctx, "record delivery", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrNotFound
	}
	return nil
}

func (r *PostgresRepository) CreateRating(ctx context.Context, rating Rating, comment *string) error {
	row := models.TicketRating{ID: uuid.New(), TicketID: rating.TicketID, Score: int16(rating.Score), Comment: comment, RatedAt: rating.RatedAt}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23505" {
			return ErrRatingExists
		}
		return r.failure(ctx, "create rating", err)
	}
	return nil
}

func (r *PostgresRepository) Emit(ctx context.Context, event Event) error {
	_, err := r.outbox.Enqueue(ctx, r.db, outbox.Event{CompanyID: event.CompanyID, AggregateType: "ticket", AggregateID: event.TicketID,
		EventType: event.Type, RoutingKey: event.RoutingKey, CorrelationID: event.CorrelationID, Payload: event.Payload, OccurredAt: event.OccurredAt})
	if err != nil {
		return r.failure(ctx, "enqueue event", err)
	}
	return nil
}
