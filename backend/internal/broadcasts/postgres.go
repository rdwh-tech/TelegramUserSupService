package broadcasts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/google/uuid"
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
		return nil, errors.New("broadcast repository: nil database")
	}
	if log == nil {
		log = slog.Default()
	}
	store, err := outbox.NewStore(db)
	if err != nil {
		return nil, err
	}
	return &PostgresRepository{db: db, log: log.With("layer", "repository", "component", "broadcasts"), outbox: store}, nil
}

func (r *PostgresRepository) WithinCompany(ctx context.Context, companyID uuid.UUID, fn func(Repository) error) error {
	return database.WithinCompany(ctx, r.db, companyID, func(tx *gorm.DB) error {
		return fn(&PostgresRepository{db: tx, log: r.log, outbox: r.outbox})
	})
}

func (r *PostgresRepository) failure(ctx context.Context, action string, err error) error {
	r.log.Error("broadcast query failed", "request_id", requestctx.RequestID(ctx), "action", action, "error", err)
	return fmt.Errorf("broadcast repository: %s: %w", action, err)
}

func (r *PostgresRepository) Create(ctx context.Context, campaign Campaign) (bool, error) {
	result := r.db.WithContext(ctx).Exec(`INSERT INTO broadcast_campaigns
		(id, company_id, created_by_user_id, request_key, message_text,entities,markdown_source,status,
		 total_recipients, sent_count, failed_count, started_at, created_at)
		VALUES (?, ?, ?, ?, ?, ?::jsonb,?, 'in_progress', 0, 0, 0, ?, ?)
		ON CONFLICT DO NOTHING`, campaign.ID, campaign.CompanyID, campaign.CreatedByUserID,
		campaign.RequestKey, campaign.MessageText, string(campaign.Entities), campaign.Source, campaign.StartedAt, campaign.CreatedAt)
	if result.Error != nil {
		return false, r.failure(ctx, "create campaign", result.Error)
	}
	return result.RowsAffected == 1, nil
}

func (r *PostgresRepository) ByRequestKey(ctx context.Context, companyID, key uuid.UUID) (Campaign, error) {
	var row models.BroadcastCampaign
	err := r.db.WithContext(ctx).Where("company_id = ? AND request_key = ?", companyID, key).Take(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Campaign{}, ErrNotFound
	}
	if err != nil {
		return Campaign{}, r.failure(ctx, "load campaign by request key", err)
	}
	return mapCampaign(row), nil
}

func (r *PostgresRepository) Campaign(ctx context.Context, companyID, campaignID uuid.UUID, lock bool) (Campaign, error) {
	query := r.db.WithContext(ctx).Where("id = ? AND company_id = ?", campaignID, companyID)
	if lock {
		query = query.Clauses(clause.Locking{Strength: "UPDATE"})
	}
	var row models.BroadcastCampaign
	err := query.Take(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Campaign{}, ErrNotFound
	}
	if err != nil {
		return Campaign{}, r.failure(ctx, "load campaign", err)
	}
	return mapCampaign(row), nil
}

func mapCampaign(row models.BroadcastCampaign) Campaign {
	campaign := Campaign{ID: row.ID, CompanyID: row.CompanyID, CreatedByUserID: row.CreatedByUserID,
		MessageText: row.MessageText, Source: row.MarkdownSource, Entities: json.RawMessage(row.Entities), Status: string(row.Status), CreatedAt: row.CreatedAt, CompletedAt: row.CompletedAt}
	if row.RequestKey != nil {
		campaign.RequestKey = *row.RequestKey
	}
	if row.TotalRecipients != nil {
		campaign.TotalRecipients = *row.TotalRecipients
	}
	if row.SentCount != nil {
		campaign.SentCount = *row.SentCount
	}
	if row.FailedCount != nil {
		campaign.FailedCount = *row.FailedCount
	}
	if row.StartedAt != nil {
		campaign.StartedAt = *row.StartedAt
	}
	return campaign
}

func (r *PostgresRepository) SnapshotRecipients(ctx context.Context, companyID, campaignID uuid.UUID) (int, error) {
	result := r.db.WithContext(ctx).Exec(`INSERT INTO broadcast_recipients
		(campaign_id, company_id, client_id, telegram_chat_id)
		SELECT ?, c.company_id, c.id, c.telegram_chat_id
		FROM clients c WHERE c.company_id = ? AND c.telegram_chat_id > 0`, campaignID, companyID)
	if result.Error != nil {
		return 0, r.failure(ctx, "snapshot recipients", result.Error)
	}
	return int(result.RowsAffected), nil
}

func (r *PostgresRepository) SetTotal(ctx context.Context, companyID, campaignID uuid.UUID, total int) error {
	result := r.db.WithContext(ctx).Model(&models.BroadcastCampaign{}).Where("id = ? AND company_id = ?", campaignID, companyID).
		Update("total_recipients", total)
	if result.Error != nil {
		return r.failure(ctx, "save recipient count", result.Error)
	}
	if result.RowsAffected != 1 {
		return ErrNotFound
	}
	return nil
}

func (r *PostgresRepository) EmitRequested(ctx context.Context, event Event) error {
	_, err := r.outbox.Enqueue(ctx, r.db, outbox.Event{CompanyID: event.CompanyID,
		AggregateType: "broadcast", AggregateID: event.CampaignID,
		EventType: "broadcast.requested", RoutingKey: "bot." + event.CompanyID.String() + ".broadcast.requested",
		CorrelationID: event.CorrelationID, Payload: event.Payload, OccurredAt: event.OccurredAt})
	if err != nil {
		return fmt.Errorf("broadcast repository: enqueue requested event: %w", err)
	}
	return nil
}

func (r *PostgresRepository) Recipients(ctx context.Context, companyID, campaignID, after uuid.UUID, limit int) ([]Recipient, error) {
	var items []Recipient
	err := r.db.WithContext(ctx).Raw(`SELECT client_id, telegram_chat_id FROM broadcast_recipients
		WHERE company_id = ? AND campaign_id = ? AND client_id > ?
		ORDER BY client_id LIMIT ?`, companyID, campaignID, after, limit).Scan(&items).Error
	if err != nil {
		return nil, r.failure(ctx, "list recipients", err)
	}
	return items, nil
}

func (r *PostgresRepository) SaveProgress(ctx context.Context, companyID, campaignID uuid.UUID, sent, failed int, completedAt *time.Time) error {
	updates := map[string]any{"sent_count": sent, "failed_count": failed}
	if completedAt != nil {
		updates["status"] = models.BroadcastCompleted
		updates["completed_at"] = *completedAt
	}
	result := r.db.WithContext(ctx).Model(&models.BroadcastCampaign{}).Where("id = ? AND company_id = ?", campaignID, companyID).Updates(updates)
	if result.Error != nil {
		return r.failure(ctx, "save progress", result.Error)
	}
	if result.RowsAffected != 1 {
		return ErrNotFound
	}
	return nil
}
