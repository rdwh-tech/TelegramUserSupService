package tickets

import (
	"context"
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
		return nil, errors.New("tickets repository: nil database")
	}
	if log == nil {
		log = slog.Default()
	}
	return &PostgresRepository{db, log.With("layer", "repository", "component", "tickets")}, nil
}

func (r *PostgresRepository) WithinCompany(ctx context.Context, companyID uuid.UUID, fn func(Repository) error) error {
	return database.WithinCompany(ctx, r.db, companyID, func(tx *gorm.DB) error {
		return fn(&PostgresRepository{tx, r.log})
	})
}

func (r *PostgresRepository) ListQueue(ctx context.Context, companyID uuid.UUID, line string) ([]Ticket, error) {
	var rows []models.Ticket
	status := "new"
	if line == "l2" {
		status = "in_progress"
	}
	err := r.db.WithContext(ctx).Where("company_id = ? AND escalation_level = ? AND status = ? AND assigned_operator_id IS NULL", companyID, line, status).
		Order("created_at, id").Find(&rows).Error
	if err != nil {
		return nil, r.failure(ctx, "list queue", err)
	}
	return r.withClients(ctx, rows)
}

func (r *PostgresRepository) ActiveForOperator(ctx context.Context, companyID, userID uuid.UUID) (*Ticket, error) {
	var row models.Ticket
	err := r.db.WithContext(ctx).Where("company_id = ? AND assigned_operator_id = ? AND status IN ?", companyID, userID, []string{"in_progress", "waiting_client"}).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return nil, nil
	}
	if err != nil {
		return nil, r.failure(ctx, "active ticket", err)
	}
	tickets, err := r.withClients(ctx, []models.Ticket{row})
	if err != nil {
		return nil, err
	}
	return &tickets[0], nil
}

func (r *PostgresRepository) ByID(ctx context.Context, companyID, ticketID uuid.UUID) (Ticket, error) {
	var row models.Ticket
	err := r.db.WithContext(ctx).Where("company_id = ? AND id = ?", companyID, ticketID).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Ticket{}, ErrNotFound
	}
	if err != nil {
		return Ticket{}, r.failure(ctx, "get ticket", err)
	}
	tickets, err := r.withClients(ctx, []models.Ticket{row})
	if err != nil {
		return Ticket{}, err
	}
	return tickets[0], nil
}

func (r *PostgresRepository) withClients(ctx context.Context, rows []models.Ticket) ([]Ticket, error) {
	result := make([]Ticket, 0, len(rows))
	if len(rows) == 0 {
		return result, nil
	}
	ids := make([]uuid.UUID, 0, len(rows))
	for _, row := range rows {
		ids = append(ids, row.ClientID)
	}
	var clients []models.Client
	if err := r.db.WithContext(ctx).Where("id IN ? AND company_id = ?", ids, rows[0].CompanyID).Find(&clients).Error; err != nil {
		return nil, r.failure(ctx, "load ticket clients", err)
	}
	byID := make(map[uuid.UUID]models.Client, len(clients))
	for _, client := range clients {
		byID[client.ID] = client
	}
	for _, row := range rows {
		client, ok := byID[row.ClientID]
		if !ok {
			return nil, ErrNotFound
		}
		result = append(result, Ticket{
			ID: row.ID, TicketNumber: row.TicketNumber, CompanyID: row.CompanyID, ClientID: row.ClientID,
			Client:             Client{ID: client.ID, CompanyID: client.CompanyID, TelegramUserID: client.TelegramUserID, TelegramChatID: client.TelegramChatID, Username: client.Username, FullName: client.FullName, CreatedAt: client.CreatedAt},
			AssignedOperatorID: row.AssignedOperatorID, SLAPolicyID: row.SLAPolicyID,
			Status: string(row.Status), EscalationLevel: string(row.EscalationLevel), FirstMessagePreview: row.FirstMessagePreview,
			EscalationReason: row.EscalationReason, EscalatedByUserID: row.EscalatedByUserID, EscalatedAt: row.EscalatedAt,
			FirstResponseAt: row.FirstResponseAt, ClosedAt: row.ClosedAt, CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt,
		})
	}
	return result, nil
}

func (r *PostgresRepository) failure(ctx context.Context, operation string, err error) error {
	r.log.Error("database operation failed", "operation", operation, "request_id", requestctx.RequestID(ctx), "error", err)
	return fmt.Errorf("tickets repository: %s: %w", operation, err)
}
