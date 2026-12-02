package tickets

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/gorm"
)

func (r *PostgresRepository) BotAuth(ctx context.Context, hash string) (BotAuth, error) {
	var row struct {
		CompanyID uuid.UUID
		Active    bool
	}
	err := r.db.WithContext(ctx).Raw(`SELECT t.company_id, c.is_active AS active FROM bot_service_tokens t
		JOIN companies c ON c.id = t.company_id WHERE t.token_hash = ? AND t.revoked_at IS NULL`, hash).Scan(&row).Error
	if err != nil {
		return BotAuth{}, r.failure(ctx, "authenticate bot", err)
	}
	return BotAuth{CompanyID: row.CompanyID, Active: row.Active}, nil
}

func (r *PostgresRepository) LockIdempotency(ctx context.Context, companyID, key uuid.UUID) error {
	if err := r.db.WithContext(ctx).Exec(`SELECT pg_advisory_xact_lock(hashtextextended(? || ':' || ?, 0))`, companyID.String(), key.String()).Error; err != nil {
		return r.failure(ctx, "lock idempotency key", err)
	}
	return nil
}

func (r *PostgresRepository) GetIdempotency(ctx context.Context, companyID, key uuid.UUID) (*IdempotencyResult, error) {
	var row models.IdempotencyRecord
	err := r.db.WithContext(ctx).Where("company_id = ? AND operation = ? AND key = ?", companyID, "create_ticket", key.String()).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return nil, nil
	}
	if err != nil {
		return nil, r.failure(ctx, "read idempotency result", err)
	}
	return &IdempotencyResult{RequestHash: row.RequestHash, Response: row.ResponseBody}, nil
}

func (r *PostgresRepository) SaveIdempotency(ctx context.Context, companyID, key uuid.UUID, hash string, response []byte, ticketID uuid.UUID) error {
	row := models.IdempotencyRecord{CompanyID: companyID, Operation: "create_ticket", Key: key.String(), RequestHash: hash,
		ResponseStatus: 201, ResponseBody: response, ResourceID: &ticketID}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.failure(ctx, "save idempotency result", err)
	}
	return nil
}

func (r *PostgresRepository) UpsertClient(ctx context.Context, companyID uuid.UUID, in CreateInput) (Client, error) {
	var row models.Client
	err := r.db.WithContext(ctx).Raw(`INSERT INTO clients(company_id, telegram_user_id, telegram_chat_id, username, full_name)
		VALUES (?, ?, ?, ?, ?) ON CONFLICT (company_id, telegram_user_id)
		DO UPDATE SET telegram_chat_id = EXCLUDED.telegram_chat_id, username = EXCLUDED.username, full_name = EXCLUDED.full_name
		RETURNING id, company_id, telegram_user_id, telegram_chat_id, username, full_name, created_at`,
		companyID, in.TelegramUserID, in.TelegramChatID, in.Username, in.FullName).Scan(&row).Error
	if err != nil {
		return Client{}, r.failure(ctx, "upsert bot client", err)
	}
	return Client{ID: row.ID, CompanyID: row.CompanyID, TelegramUserID: row.TelegramUserID, TelegramChatID: row.TelegramChatID,
		Username: row.Username, FullName: row.FullName, CreatedAt: row.CreatedAt}, nil
}

func (r *PostgresRepository) ActiveForClient(ctx context.Context, companyID, clientID uuid.UUID) (*Ticket, error) {
	var row models.Ticket
	err := r.db.WithContext(ctx).Where("company_id = ? AND client_id = ? AND status <> 'closed'", companyID, clientID).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return nil, nil
	}
	if err != nil {
		return nil, r.failure(ctx, "check active client ticket", err)
	}
	return &Ticket{ID: row.ID, TicketNumber: row.TicketNumber, Status: string(row.Status)}, nil
}

func (r *PostgresRepository) CreateSettings(ctx context.Context, companyID uuid.UUID) (TicketSettings, error) {
	var policy models.CompanySLAPolicy
	if err := r.db.WithContext(ctx).Where("company_id = ? AND is_active = true", companyID).Order("version DESC").First(&policy).Error; err != nil {
		return TicketSettings{}, r.failure(ctx, "load SLA policy", err)
	}
	if err := r.db.WithContext(ctx).Exec(`INSERT INTO company_schedule_versions(company_id, version, schedule)
		SELECT ?, 1, COALESCE(jsonb_agg(jsonb_build_object('day_of_week', s.day_of_week,
		'is_working_day', s.is_working_day, 'start_time', s.start_time, 'end_time', s.end_time,
		'timezone', s.timezone) ORDER BY s.day_of_week) FILTER (WHERE s.id IS NOT NULL), '[]'::jsonb)
		FROM company_schedules s WHERE s.company_id = ?
		HAVING NOT EXISTS (SELECT 1 FROM company_schedule_versions WHERE company_id = ?)
		ON CONFLICT (company_id, version) DO NOTHING`, companyID, companyID, companyID).Error; err != nil {
		return TicketSettings{}, r.failure(ctx, "ensure schedule snapshot", err)
	}
	var schedule models.CompanyScheduleVersion
	if err := r.db.WithContext(ctx).Where("company_id = ?", companyID).Order("version DESC").First(&schedule).Error; err != nil {
		return TicketSettings{}, r.failure(ctx, "load schedule snapshot", err)
	}
	return TicketSettings{PolicyID: policy.ID, PolicyVersion: policy.Version,
		FRTL1: policy.FRTLimitMinutesL1, TTRL1: policy.TTRLimitMinutesL1, ARTL1: policy.ARTLimitMinutesL1,
		FRTL2: policy.FRTLimitMinutesL2, TTRL2: policy.TTRLimitMinutesL2, ARTL2: policy.ARTLimitMinutesL2,
		ScheduleVersionID: schedule.ID, Schedule: schedule.Schedule}, nil
}

func (r *PostgresRepository) CreateBotTicket(ctx context.Context, ticket Ticket, settings TicketSettings) (Ticket, error) {
	row := models.Ticket{ID: ticket.ID, CompanyID: ticket.CompanyID, ClientID: ticket.ClientID, SLAPolicyID: settings.PolicyID,
		ScheduleVersionID: &settings.ScheduleVersionID, CurrentCycleNumber: 1, Status: models.TicketStatusNew,
		EscalationLevel: models.EscalationLevelL1, CreatedAt: ticket.CreatedAt, UpdatedAt: ticket.UpdatedAt}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return Ticket{}, r.createFailure(ctx, err)
	}
	cycle := models.TicketCycle{TicketID: row.ID, CycleNumber: 1, SLAPolicyID: settings.PolicyID, ScheduleVersionID: settings.ScheduleVersionID,
		EscalationLevel: models.EscalationLevelL1, StartedAt: ticket.CreatedAt}
	if err := r.db.WithContext(ctx).Create(&cycle).Error; err != nil {
		return Ticket{}, r.failure(ctx, "create ticket cycle", err)
	}
	ticket.TicketNumber = row.TicketNumber
	return ticket, nil
}

func (r *PostgresRepository) SaveReopen(ctx context.Context, ticket Ticket, at time.Time) error {
	result := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("id = ? AND company_id = ? AND status = 'closed'", ticket.ID, ticket.CompanyID).
		Updates(map[string]any{"status": models.TicketStatusNew, "escalation_level": models.EscalationLevelL1,
			"assigned_operator_id": nil, "current_cycle_number": ticket.CurrentCycleNumber + 1,
			"escalation_reason": nil, "escalated_by_user_id": nil, "escalated_at": nil, "first_response_at": nil,
			"closed_at": nil, "closed_by_user_id": nil, "updated_at": at})
	if result.Error != nil {
		var pgErr *pgconn.PgError
		if errors.As(result.Error, &pgErr) && pgErr.Code == "23505" && pgErr.ConstraintName == "idx_uq_active_ticket_per_client" {
			return ErrReopenNotAllowed
		}
		return r.failure(ctx, "reopen bot ticket", result.Error)
	}
	if result.RowsAffected != 1 {
		return ErrReopenNotAllowed
	}
	var row models.Ticket
	if err := r.db.WithContext(ctx).Where("id = ? AND company_id = ?", ticket.ID, ticket.CompanyID).First(&row).Error; err != nil {
		return r.failure(ctx, "load reopened ticket", err)
	}
	cycle := models.TicketCycle{TicketID: ticket.ID, CycleNumber: ticket.CurrentCycleNumber + 1, SLAPolicyID: row.SLAPolicyID,
		ScheduleVersionID: *row.ScheduleVersionID, EscalationLevel: models.EscalationLevelL1, StartedAt: at}
	if err := r.db.WithContext(ctx).Create(&cycle).Error; err != nil {
		return r.failure(ctx, "create reopened cycle", err)
	}
	return nil
}

func (r *PostgresRepository) createFailure(ctx context.Context, err error) error {
	var pgErr *pgconn.PgError
	if errors.As(err, &pgErr) && pgErr.Code == "23505" && pgErr.ConstraintName == "idx_uq_active_ticket_per_client" {
		return ErrClientActive
	}
	return r.failure(ctx, "save bot ticket", err)
}
