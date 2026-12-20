package tickets

import (
	"context"
	"errors"
	"fmt"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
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
	reserved bool
	db       *gorm.DB
	log      *slog.Logger
	outbox   *outbox.Store
}

func NewPostgresRepository(db *gorm.DB, log *slog.Logger) (*PostgresRepository, error) {
	if db == nil {
		return nil, errors.New("tickets repository: nil database")
	}
	if log == nil {
		log = slog.Default()
	}
	store, err := outbox.NewStore(db)
	if err != nil {
		return nil, err
	}
	return &PostgresRepository{db: db, log: log.With("layer", "repository", "component", "tickets"), outbox: store}, nil
}

func (r *PostgresRepository) WithinCompany(ctx context.Context, companyID uuid.UUID, fn func(Repository) error) error {
	return database.WithinCompany(ctx, r.db, companyID, func(tx *gorm.DB) error {
		if err := dispatch.Lock(tx, companyID); err != nil {
			return err
		}
		return fn(&PostgresRepository{db: tx, log: r.log, outbox: r.outbox})
	})
}

func (r *PostgresRepository) LockOperator(ctx context.Context, companyID, operatorID uuid.UUID) (Operator, error) {
	var row models.User
	err := r.db.WithContext(ctx).Clauses(clause.Locking{Strength: "UPDATE"}).Where("id = ? AND company_id = ?", operatorID, companyID).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Operator{}, ErrAccessDenied
	}
	if err != nil {
		return Operator{}, r.failure(ctx, "lock operator", err)
	}
	return Operator{ID: row.ID, CompanyID: row.CompanyID, Role: string(row.Role), IsBlocked: row.IsBlocked}, nil
}

func (r *PostgresRepository) HasActive(ctx context.Context, companyID, operatorID uuid.UUID) (bool, error) {
	var count int64
	err := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND assigned_operator_id = ? AND status IN ?", companyID, operatorID, []string{"in_progress", "waiting_client"}).Count(&count).Error
	if err != nil {
		return false, r.failure(ctx, "check active ticket", err)
	}
	return count > 0, nil
}

func (r *PostgresRepository) LockTicket(ctx context.Context, companyID, ticketID uuid.UUID) (Ticket, error) {
	var row models.Ticket
	err := r.db.WithContext(ctx).Clauses(clause.Locking{Strength: "UPDATE"}).Where("company_id = ? AND id = ?", companyID, ticketID).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Ticket{}, ErrNotFound
	}
	if err != nil {
		return Ticket{}, r.failure(ctx, "lock ticket", err)
	}
	items, err := r.withClients(ctx, []models.Ticket{row})
	if err != nil {
		return Ticket{}, err
	}
	return items[0], nil
}

func (r *PostgresRepository) SaveAssignment(ctx context.Context, companyID, ticketID, operatorID uuid.UUID, at time.Time) error {
	result := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND id = ?", companyID, ticketID).
		Updates(map[string]any{"assigned_operator_id": operatorID, "status": models.TicketStatusInProgress, "updated_at": at})
	if result.Error != nil {
		var pgErr *pgconn.PgError
		if errors.As(result.Error, &pgErr) && pgErr.Code == "23505" && pgErr.ConstraintName == "idx_uq_active_ticket_per_operator" {
			return ErrActiveExists
		}
		return r.failure(ctx, "assign ticket", result.Error)
	}
	if result.RowsAffected != 1 {
		return ErrNotFound
	}
	if r.reserved {
		return nil
	}
	return dispatch.AssignmentChanged(r.db, companyID, operatorID, true)
}

func (r *PostgresRepository) AddStatusChange(ctx context.Context, change StatusChange) error {
	row := models.TicketStatusHistory{ID: uuid.New(), TicketID: change.TicketID, NewStatus: models.TicketStatus(change.NewStatus),
		TriggerType: models.StatusTriggerType(change.Trigger), CreatedAt: change.CreatedAt, Comment: change.Comment}
	if change.UserID != uuid.Nil {
		row.ChangedByUserID = &change.UserID
	}
	old := models.TicketStatus(change.OldStatus)
	row.OldStatus = &old
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.failure(ctx, "record status change", err)
	}
	return nil
}

func (r *PostgresRepository) Emit(ctx context.Context, event IntegrationEvent) error {
	_, err := r.outbox.Enqueue(ctx, r.db, outbox.Event{CompanyID: event.CompanyID, AggregateType: "ticket", AggregateID: event.TicketID,
		EventType: event.Type, RoutingKey: event.RoutingKey, CorrelationID: event.CorrelationID, Payload: event.Payload, OccurredAt: event.OccurredAt})
	if err != nil {
		return fmt.Errorf("tickets repository: enqueue event: %w", err)
	}
	return nil
}

func (r *PostgresRepository) SaveEscalation(ctx context.Context, ticket Ticket, operatorID uuid.UUID, reason *string, at time.Time) error {
	result := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("id = ? AND company_id = ?", ticket.ID, ticket.CompanyID).
		Updates(map[string]any{"assigned_operator_id": nil, "status": models.TicketStatusInProgress, "escalation_level": models.EscalationLevelL2,
			"escalation_reason": reason, "escalated_by_user_id": operatorID, "escalated_at": at, "updated_at": at})
	if result.Error != nil {
		return r.failure(ctx, "escalate ticket", result.Error)
	}
	if result.RowsAffected != 1 {
		return ErrNotFound
	}
	cycle := r.db.WithContext(ctx).Model(&models.TicketCycle{}).Where("ticket_id = ? AND cycle_number = ?", ticket.ID, ticket.CurrentCycleNumber).
		Updates(map[string]any{"escalation_level": models.EscalationLevelL2, "escalated_at": at})
	if cycle.Error != nil {
		return r.failure(ctx, "escalate ticket cycle", cycle.Error)
	}
	if cycle.RowsAffected != 1 {
		return ErrNotFound
	}
	return dispatch.AssignmentChanged(r.db, ticket.CompanyID, operatorID, false)
}

func (r *PostgresRepository) SaveClosure(ctx context.Context, ticket Ticket, operatorID uuid.UUID, at time.Time) error {
	result := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("id = ? AND company_id = ?", ticket.ID, ticket.CompanyID).
		Updates(map[string]any{"status": models.TicketStatusClosed, "assigned_operator_id": nil, "last_operator_id": operatorID,
			"closed_by_user_id": operatorID, "closed_at": at, "updated_at": at})
	if result.Error != nil {
		return r.failure(ctx, "close ticket", result.Error)
	}
	if result.RowsAffected != 1 {
		return ErrNotFound
	}
	cycle := r.db.WithContext(ctx).Model(&models.TicketCycle{}).Where("ticket_id = ? AND cycle_number = ?", ticket.ID, ticket.CurrentCycleNumber).
		Updates(map[string]any{"closed_by_user_id": operatorID, "last_operator_id": operatorID, "closed_at": at})
	if cycle.Error != nil {
		return r.failure(ctx, "close ticket cycle", cycle.Error)
	}
	if cycle.RowsAffected != 1 {
		return ErrNotFound
	}
	return dispatch.AssignmentChanged(r.db, ticket.CompanyID, operatorID, false)
}

func (r *PostgresRepository) HasRating(ctx context.Context, ticketID uuid.UUID) (bool, error) {
	var count int64
	if err := r.db.WithContext(ctx).Model(&models.TicketRating{}).Where("ticket_id = ?", ticketID).Count(&count).Error; err != nil {
		return false, r.failure(ctx, "check ticket rating", err)
	}
	return count > 0, nil
}

func (r *PostgresRepository) ListQueue(ctx context.Context, companyID uuid.UUID, line string) ([]Ticket, error) {
	var rows []models.Ticket
	status := "new"
	if line == "l2" {
		status = "in_progress"
	}
	err := r.db.WithContext(ctx).Model(&models.Ticket{}).Select("tickets.*").
		Joins("LEFT JOIN ticket_sla_metrics AS metrics ON metrics.ticket_id = tickets.id").
		Where("tickets.company_id = ? AND tickets.escalation_level = ? AND tickets.status = ? AND tickets.assigned_operator_id IS NULL", companyID, line, status).
		Order(`CASE metrics.sla_status WHEN 'breached' THEN 0 WHEN 'warning' THEN 1 WHEN 'ok' THEN 2 WHEN 'paused' THEN 3 ELSE 4 END, tickets.created_at, tickets.id`).Find(&rows).Error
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
	var offers []struct{ TicketID uuid.UUID }
	ticketIDs := make([]uuid.UUID, 0, len(rows))
	for _, row := range rows {
		ticketIDs = append(ticketIDs, row.ID)
	}
	if err := r.db.WithContext(ctx).Table("ticket_offers").Select("ticket_id").Where("company_id=? AND ticket_id IN ? AND outcome IS NULL", rows[0].CompanyID, ticketIDs).Scan(&offers).Error; err != nil {
		return nil, err
	}
	reserved := map[uuid.UUID]bool{}
	for _, o := range offers {
		reserved[o.TicketID] = true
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
		result = append(result, Ticket{QueuedAt: row.QueuedAt, AssignmentID: row.AssignmentID, Reserved: reserved[row.ID],
			ID: row.ID, TicketNumber: row.TicketNumber, CompanyID: row.CompanyID, ClientID: row.ClientID,
			Client:             Client{ID: client.ID, CompanyID: client.CompanyID, TelegramUserID: client.TelegramUserID, TelegramChatID: client.TelegramChatID, Username: client.Username, FullName: client.FullName, CreatedAt: client.CreatedAt},
			AssignedOperatorID: row.AssignedOperatorID, LastOperatorID: row.LastOperatorID, SLAPolicyID: row.SLAPolicyID,
			Status: string(row.Status), EscalationLevel: string(row.EscalationLevel), FirstMessagePreview: row.FirstMessagePreview,
			EscalationReason: row.EscalationReason, EscalatedByUserID: row.EscalatedByUserID, EscalatedAt: row.EscalatedAt,
			FirstResponseAt: row.FirstResponseAt, ClosedAt: row.ClosedAt, CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt, CurrentCycleNumber: row.CurrentCycleNumber,
		})
	}
	if err := r.attachSLA(ctx, result); err != nil {
		return nil, err
	}
	if err := r.attachRatings(ctx, result); err != nil {
		return nil, err
	}
	return result, nil
}

func (r *PostgresRepository) attachRatings(ctx context.Context, tickets []Ticket) error {
	var ids []uuid.UUID
	for _, ticket := range tickets {
		if ticket.Status == "closed" {
			ids = append(ids, ticket.ID)
		}
	}
	if len(ids) == 0 {
		return nil
	}
	var ratings []models.TicketRating
	if err := r.db.WithContext(ctx).Select("ticket_id", "score").Where("ticket_id IN ?", ids).Find(&ratings).Error; err != nil {
		return r.failure(ctx, "load ticket ratings", err)
	}
	scores := make(map[uuid.UUID]*int16, len(ratings))
	for i := range ratings {
		scores[ratings[i].TicketID] = &ratings[i].Score
	}
	for i := range tickets {
		tickets[i].RatingScore = scores[tickets[i].ID]
	}
	return nil
}

func (r *PostgresRepository) attachSLA(ctx context.Context, tickets []Ticket) error {
	if len(tickets) == 0 {
		return nil
	}
	ids := make([]uuid.UUID, 0, len(tickets))
	for _, ticket := range tickets {
		ids = append(ids, ticket.ID)
	}
	var metrics []models.TicketSLAMetric
	if err := r.db.WithContext(ctx).Where("ticket_id IN ?", ids).Find(&metrics).Error; err != nil {
		return r.failure(ctx, "load ticket SLA", err)
	}
	byTicket := make(map[uuid.UUID]string, len(metrics))
	for _, metric := range metrics {
		byTicket[metric.TicketID] = string(metric.SLAStatus)
	}
	for i := range tickets {
		if status, ok := byTicket[tickets[i].ID]; ok {
			tickets[i].SLAStatus = &status
		}
	}
	return nil
}

func (r *PostgresRepository) failure(ctx context.Context, operation string, err error) error {
	r.log.Error("database operation failed", "operation", operation, "request_id", requestctx.RequestID(ctx), "error", err)
	return fmt.Errorf("tickets repository: %s: %w", operation, err)
}

func (r *PostgresRepository) ManualAllowed() error {
	var auto bool
	if err := r.db.Raw("SELECT dispatch_mode='auto' FROM companies WHERE id=current_setting('app.current_company_id')::uuid").Row().Scan(&auto); err != nil {
		return err
	}
	if auto {
		return dispatch.Auto
	}
	return nil
}
func (s *Service) AssignReserved(ctx context.Context, db *gorm.DB, a dispatch.Actor, id uuid.UUID, at time.Time) error {
	repo, err := NewPostgresRepository(db, s.log)
	if err != nil {
		return err
	}
	repo.reserved = true
	p := auth.Principal{User: auth.User{ID: a.ID, CompanyID: &a.Company, Role: auth.Role(a.Role)}}
	return s.assignTx(ctx, repo, p, a.Company, id, at, &Ticket{})
}
