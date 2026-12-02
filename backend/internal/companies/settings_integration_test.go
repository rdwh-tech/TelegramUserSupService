//go:build integration

package companies

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func settingsTestDB(t *testing.T) *gorm.DB {
	t.Helper()
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	if err != nil {
		t.Fatal(err)
	}
	schema := "settings_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if err := admin.Exec(fmt.Sprintf(`CREATE SCHEMA %q`, schema)).Error; err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := admin.Exec(fmt.Sprintf(`DROP SCHEMA %q CASCADE`, schema)).Error; err != nil {
			t.Errorf("drop schema: %v", err)
		}
		if sqlDB, err := admin.DB(); err == nil {
			_ = sqlDB.Close()
		}
	})
	parsed, err := url.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	q := parsed.Query()
	q.Set("search_path", schema)
	parsed.RawQuery = q.Encode()
	db, err := gorm.Open(postgres.Open(parsed.String()), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	if err != nil {
		t.Fatal(err)
	}
	if err := models.MigrateUp(db); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if sqlDB, err := db.DB(); err == nil {
			_ = sqlDB.Close()
		}
	})
	return db
}

func TestSettingsRepositoryTenantIsolationAndOutbox(t *testing.T) {
	db := settingsTestDB(t)
	companyID, otherID := uuid.New(), uuid.New()
	adminID, otherAdminID := uuid.New(), uuid.New()
	for _, id := range []uuid.UUID{companyID, otherID} {
		if err := db.Exec(`INSERT INTO companies(id, name) VALUES (?, 'Test company')`, id).Error; err != nil {
			t.Fatal(err)
		}
	}
	if err := db.Exec(`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES
		(?, ?, 'settings-admin-a', 'unused', 'Admin A', 'admin'),
		(?, ?, 'settings-admin-b', 'unused', 'Admin B', 'admin')`, adminID, companyID, otherAdminID, otherID).Error; err != nil {
		t.Fatal(err)
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []uuid.UUID{companyID, otherID} {
		if err := repo.WithinTransaction(context.Background(), func(tx Repository) error { return tx.CreateBotConfig(context.Background(), id, time.Now().UTC()) }); err != nil {
			t.Fatal(err)
		}
	}
	verifier := &verifierStub{username: "test_bot"}
	service, err := NewSettingsService(repo, verifier, "test-secret", nil)
	if err != nil {
		t.Fatal(err)
	}
	admin := auth.Principal{User: auth.User{ID: adminID, CompanyID: &companyID, Role: auth.RoleAdmin}}
	otherAdmin := auth.Principal{User: auth.User{ID: otherAdminID, CompanyID: &otherID, Role: auth.RoleAdmin}}
	faq, err := service.CreateFAQ(context.Background(), admin, "Question", "Answer", 2)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := service.UpdateFAQ(context.Background(), otherAdmin, faq.ID, FAQPatch{Answer: ptr("Different")}); !errors.Is(err, ErrSettingsNotFound) {
		t.Fatalf("cross-company update error=%v", err)
	}
	visible, err := service.ListFAQs(context.Background(), admin)
	if err != nil || len(visible) != 1 || visible[0].ID != faq.ID {
		t.Fatalf("own FAQs=%+v error=%v", visible, err)
	}
	otherVisible, err := service.ListFAQs(context.Background(), otherAdmin)
	if err != nil || len(otherVisible) != 0 {
		t.Fatalf("other FAQs=%+v error=%v", otherVisible, err)
	}
	active := false
	if _, err := service.UpdateFAQ(context.Background(), admin, faq.ID, FAQPatch{IsActive: &active}); err != nil {
		t.Fatal(err)
	}
	botFAQ, err := service.BotFAQs(context.Background(), companyID)
	if err != nil || len(botFAQ) != 0 {
		t.Fatalf("inactive FAQ visible to bot: %+v error=%v", botFAQ, err)
	}
	welcome := "Добро пожаловать"
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{WelcomeMessage: &welcome}); err != nil {
		t.Fatal(err)
	}
	config, err := service.BotConfig(context.Background(), companyID)
	if err != nil || config.WelcomeMessage != welcome {
		t.Fatalf("config=%+v error=%v", config, err)
	}
	token := "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &token}); err != nil {
		t.Fatal(err)
	}
	var stored struct {
		Hash       string `gorm:"column:bot_token_hash"`
		Ciphertext []byte `gorm:"column:bot_token_ciphertext"`
	}
	if err := db.Raw(`SELECT bot_token_hash, bot_token_ciphertext FROM bot_configs WHERE company_id = ?`, companyID).Scan(&stored).Error; err != nil {
		t.Fatal(err)
	}
	if stored.Hash == "" || len(stored.Ciphertext) == 0 || strings.Contains(string(stored.Ciphertext), token) {
		t.Fatal("Telegram credential was not stored securely")
	}
	var count int64
	if err := db.Raw(`SELECT count(*) FROM outbox_events WHERE company_id = ? AND event_type = 'company.config_updated'`, companyID).Scan(&count).Error; err != nil {
		t.Fatal(err)
	}
	if count != 3 {
		t.Fatalf("outbox events=%d want 3", count)
	}
	if err := service.DeleteFAQ(context.Background(), admin, faq.ID); err != nil {
		t.Fatal(err)
	}
	if err := service.DeleteFAQ(context.Background(), otherAdmin, faq.ID); !errors.Is(err, ErrSettingsNotFound) {
		t.Fatalf("cross-company delete error=%v", err)
	}
}
