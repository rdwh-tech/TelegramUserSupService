package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
	"gorm.io/gorm"
)

type PostgresRepository struct {
	db  *gorm.DB
	log *slog.Logger
}

func NewPostgresRepository(db *gorm.DB, log *slog.Logger) (*PostgresRepository, error) {
	if db == nil {
		return nil, errors.New("realtime: nil database")
	}
	if log == nil {
		log = slog.Default()
	}
	return &PostgresRepository{db: db, log: log.With("layer", "repository", "component", "realtime")}, nil
}

func (r *PostgresRepository) failure(ctx context.Context, action string, err error) error {
	r.log.Error("realtime query failed", "request_id", requestctx.RequestID(ctx), "action", action, "error", err)
	return fmt.Errorf("realtime repository: %s: %w", action, err)
}

func (r *PostgresRepository) Ticket(ctx context.Context, companyID, ticketID uuid.UUID) (Ticket, error) {
	var result Ticket
	err := database.WithinCompany(ctx, r.db, companyID, func(tx *gorm.DB) error {
		var row models.Ticket
		e := tx.WithContext(ctx).Where("id = ? AND company_id = ?", ticketID, companyID).Take(&row).Error
		if errors.Is(e, gorm.ErrRecordNotFound) {
			return ErrNotFound
		}
		if e != nil {
			return r.failure(ctx, "load ticket", e)
		}
		var client models.Client
		if e = tx.WithContext(ctx).Where("id = ? AND company_id = ?", row.ClientID, companyID).Take(&client).Error; e != nil {
			return r.failure(ctx, "load client", e)
		}
		result = Ticket{ID: row.ID, CompanyID: row.CompanyID, ClientID: row.ClientID, Number: row.TicketNumber,
			Status: string(row.Status), Level: string(row.EscalationLevel), AssignedOperatorID: row.AssignedOperatorID,
			CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt,
			Client: Client{ID: client.ID, TelegramUserID: client.TelegramUserID, TelegramChatID: client.TelegramChatID,
				Username: client.Username, FullName: client.FullName, CreatedAt: client.CreatedAt}}
		result.QueuedAt, result.AssignmentID = row.QueuedAt, row.AssignmentID
		if row.QueuedAt != nil {
			if err := tx.Raw("SELECT EXISTS(SELECT 1 FROM ticket_offers WHERE company_id=? AND ticket_id=? AND outcome IS NULL)", companyID, ticketID).Scan(&result.Reserved).Error; err != nil {
				return r.failure(ctx, "load reservation", err)
			}
		}
		var metric models.TicketSLAMetric
		e = tx.WithContext(ctx).Where("ticket_id = ?", ticketID).Take(&metric).Error
		if e == nil {
			status := string(metric.SLAStatus)
			result.SLAStatus = &status
		}
		if e != nil && !errors.Is(e, gorm.ErrRecordNotFound) {
			return r.failure(ctx, "load SLA", e)
		}
		return nil
	})
	return result, err
}

func (r *PostgresRepository) Message(ctx context.Context, companyID, messageID uuid.UUID) (Message, error) {
	var result Message
	err := database.WithinCompany(ctx, r.db, companyID, func(tx *gorm.DB) error {
		var row models.TicketMessage
		e := tx.WithContext(ctx).Table("ticket_messages AS m").Select("m.*").Joins("JOIN tickets t ON t.id = m.ticket_id").
			Where("t.company_id = ? AND m.id = ?", companyID, messageID).Take(&row).Error
		if errors.Is(e, gorm.ErrRecordNotFound) {
			return ErrNotFound
		}
		if e != nil {
			return r.failure(ctx, "load message", e)
		}
		var attachments []models.MessageAttachment
		if e = tx.WithContext(ctx).Where("message_id = ?", messageID).Order("id").Find(&attachments).Error; e != nil {
			return r.failure(ctx, "load attachments", e)
		}
		result = Message{ID: row.ID, TicketID: row.TicketID, SenderType: string(row.SenderType), SenderUserID: row.SenderUserID,
			Content: row.Content, Entities: json.RawMessage(row.Entities), DeliveryStatus: string(row.DeliveryStatus), CreatedAt: row.CreatedAt,
			Attachments: make([]Attachment, 0, len(attachments))}
		for _, a := range attachments {
			name := ""
			if a.FileName != nil {
				name = *a.FileName
			}
			result.Attachments = append(result.Attachments, Attachment{ID: a.ID, FileType: string(a.FileType), FileName: name, FileSizeBytes: a.FileSizeBytes})
		}
		return nil
	})
	return result, err
}
