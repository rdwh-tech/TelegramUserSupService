package companies

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"gorm.io/datatypes"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/outbox"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

func (r *PostgresRepository) WithinCompany(ctx context.Context, id uuid.UUID, fn func(SettingsRepository) error) error {
	return database.WithinCompany(ctx, r.db, id, func(tx *gorm.DB) error { return fn(r.withDB(tx)) })
}

func (r *PostgresRepository) Company(ctx context.Context, id uuid.UUID) (Company, error) {
	var row models.Company
	err := r.db.WithContext(ctx).Where("id = ?", id).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Company{}, ErrSettingsNotFound
	}
	if err != nil {
		return Company{}, r.fail(ctx, "get company", err)
	}
	return Company{ID: row.ID, Name: row.Name, Description: row.Description, IsActive: row.IsActive, CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt}, nil
}

func (r *PostgresRepository) BotSettings(ctx context.Context, companyID uuid.UUID, lock bool) (BotSettings, error) {
	var row models.BotConfig
	query := r.db.WithContext(ctx).Where("company_id = ?", companyID)
	if lock {
		query = query.Clauses(clause.Locking{Strength: "UPDATE"})
	}
	err := query.First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return BotSettings{}, ErrSettingsNotFound
	}
	if err != nil {
		return BotSettings{}, r.fail(ctx, "get bot settings", err)
	}
	return BotSettings{ID: row.ID, CompanyID: row.CompanyID, TokenHash: row.BotTokenHash, TokenCiphertext: row.BotTokenCiphertext,
		Username: row.BotUsername, WelcomeMessage: row.WelcomeMessage, Source: row.WelcomeSource, Entities: json.RawMessage(row.WelcomeEntities), IsConnected: row.IsConnected, CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt}, nil
}

func (r *PostgresRepository) SaveBotSettings(ctx context.Context, settings BotSettings) error {
	res := r.db.WithContext(ctx).Model(&models.BotConfig{}).Where("id = ? AND company_id = ?", settings.ID, settings.CompanyID).
		Updates(map[string]any{"bot_token_hash": settings.TokenHash, "bot_token_ciphertext": settings.TokenCiphertext, "bot_username": settings.Username,
			"welcome_message": settings.WelcomeMessage, "welcome_entities": datatypes.JSON(settings.Entities), "welcome_source": settings.Source, "is_connected": settings.IsConnected, "updated_at": settings.UpdatedAt})
	if res.Error != nil {
		return r.fail(ctx, "save bot settings", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrSettingsNotFound
	}
	return nil
}

func mapFAQ(row models.CompanyFAQ) FAQ {
	return FAQ{ID: row.ID, CompanyID: row.CompanyID, Question: row.Question, Answer: row.Answer, Source: row.AnswerSource, Entities: json.RawMessage(row.Entities), SortOrder: row.SortOrder,
		IsActive: row.IsActive, CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt}
}

func (r *PostgresRepository) ListFAQs(ctx context.Context, companyID uuid.UUID, activeOnly bool) ([]FAQ, error) {
	var rows []models.CompanyFAQ
	query := r.db.WithContext(ctx).Where("company_id = ?", companyID)
	if activeOnly {
		query = query.Where("is_active = true")
	}
	if err := query.Order("sort_order ASC, id ASC").Find(&rows).Error; err != nil {
		return nil, r.fail(ctx, "list FAQs", err)
	}
	items := make([]FAQ, 0, len(rows))
	for _, row := range rows {
		items = append(items, mapFAQ(row))
	}
	return items, nil
}

func (r *PostgresRepository) FAQ(ctx context.Context, companyID, id uuid.UUID) (FAQ, error) {
	var row models.CompanyFAQ
	err := r.db.WithContext(ctx).Where("company_id = ? AND id = ?", companyID, id).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return FAQ{}, ErrSettingsNotFound
	}
	if err != nil {
		return FAQ{}, r.fail(ctx, "get FAQ", err)
	}
	return mapFAQ(row), nil
}

func (r *PostgresRepository) CreateFAQ(ctx context.Context, faq FAQ) error {
	row := models.CompanyFAQ{ID: faq.ID, CompanyID: faq.CompanyID, Question: faq.Question, Answer: faq.Answer, AnswerSource: faq.Source, Entities: datatypes.JSON(faq.Entities),
		SortOrder: faq.SortOrder, IsActive: faq.IsActive, CreatedAt: faq.CreatedAt, UpdatedAt: faq.UpdatedAt}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.fail(ctx, "create FAQ", err)
	}
	return nil
}

func (r *PostgresRepository) SaveFAQ(ctx context.Context, faq FAQ) error {
	res := r.db.WithContext(ctx).Model(&models.CompanyFAQ{}).Where("company_id = ? AND id = ?", faq.CompanyID, faq.ID).
		Updates(map[string]any{"question": faq.Question, "answer": faq.Answer, "entities": datatypes.JSON(faq.Entities), "answer_source": faq.Source, "sort_order": faq.SortOrder, "is_active": faq.IsActive, "updated_at": faq.UpdatedAt})
	if res.Error != nil {
		return r.fail(ctx, "save FAQ", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrSettingsNotFound
	}
	return nil
}

func (r *PostgresRepository) DeleteFAQ(ctx context.Context, companyID, id uuid.UUID) error {
	res := r.db.WithContext(ctx).Where("company_id = ? AND id = ?", companyID, id).Delete(&models.CompanyFAQ{})
	if res.Error != nil {
		return r.fail(ctx, "delete FAQ", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrSettingsNotFound
	}
	return nil
}

func (r *PostgresRepository) EmitSettingsEvent(ctx context.Context, companyID uuid.UUID, eventType string, payload []byte, at time.Time) error {
	store, err := outbox.NewStore(r.db)
	if err != nil {
		return err
	}
	correlationID, _ := uuid.Parse(requestctx.RequestID(ctx))
	_, err = store.Enqueue(ctx, r.db, outbox.Event{CompanyID: companyID, AggregateType: "company", AggregateID: companyID,
		EventType: eventType, RoutingKey: fmt.Sprintf("bot.%s.%s", companyID, eventType), CorrelationID: correlationID, Payload: payload, OccurredAt: at})
	if err != nil {
		return r.fail(ctx, "enqueue settings event", err)
	}
	return nil
}

func (r *PostgresRepository) AuditSettings(ctx context.Context, companyID, userID uuid.UUID, targetType string, targetID uuid.UUID, at time.Time) error {
	row := models.AuditLog{CompanyID: &companyID, UserID: &userID, ActionType: models.AuditBotSettingsUpdated,
		TargetType: &targetType, CreatedAt: at}
	target := targetID.String()
	row.TargetID = &target
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.fail(ctx, "audit settings", err)
	}
	return nil
}

// ConnectedBots is used only by the local worker supervisor, before a tenant is selected.
func (r *PostgresRepository) ConnectedBots(ctx context.Context) ([]BotSettings, error) {
	var rows []BotSettings
	err := r.db.WithContext(ctx).Raw(`SELECT b.company_id, b.bot_token_hash AS token_hash, b.bot_token_ciphertext AS token_ciphertext
 FROM bot_configs b JOIN companies c ON c.id=b.company_id
 WHERE c.is_active AND b.is_connected AND b.bot_token_ciphertext IS NOT NULL
 ORDER BY b.created_at, b.id`).Scan(&rows).Error
	if err != nil {
		return nil, r.fail(ctx, "list connected bots", err)
	}
	return rows, nil
}

// Called with the company bot config locked, in the same transaction as the new binding.
func (r *PostgresRepository) PrepareBotReplacement(ctx context.Context, id uuid.UUID, differentBot bool) error {
	db := r.db.WithContext(ctx)
	if differentBot {
		var busy bool
		if err := db.Raw(`SELECT EXISTS (SELECT 1 FROM tickets WHERE company_id=? AND status <> 'closed')
   OR EXISTS (SELECT 1 FROM broadcast_campaigns WHERE company_id=? AND status='in_progress')`, id, id).Scan(&busy).Error; err != nil {
			return r.fail(ctx, "check active bot work", err)
		}
		if busy {
			return ErrBotBusy
		}
		// Keep history, but exclude previous chats from broadcasts until /start on the new bot.
		if err := db.Exec("UPDATE clients SET telegram_chat_id=0 WHERE company_id=? AND telegram_chat_id<>0", id).Error; err != nil {
			return r.fail(ctx, "disconnect old chats", err)
		}
	}
	if err := db.Exec("UPDATE miniapp_sessions SET revoked_at=now() WHERE company_id=? AND revoked_at IS NULL", id).Error; err != nil {
		return r.fail(ctx, "revoke mini app sessions", err)
	}
	return nil
}
