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
	faq, err := service.CreateFAQ(context.Background(), admin, "Question", "**Answer**", 2, "md1")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := service.UpdateFAQ(context.Background(), otherAdmin, faq.ID, FAQPatch{Answer: ptr("Different")}); !errors.Is(err, ErrSettingsNotFound) {
		t.Fatalf("cross-company update error=%v", err)
	}
	visible, err := service.ListFAQs(context.Background(), admin)
	if err != nil || len(visible) != 1 || visible[0].ID != faq.ID || visible[0].Answer != "Answer" || visible[0].Source == nil || len(visible[0].Entities) < 3 {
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
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{WelcomeMessage: ptr("**" + welcome + "**"), Format: "md1"}); err != nil {
		t.Fatal(err)
	}
	config, err := service.BotConfig(context.Background(), companyID)
	if err != nil || config.WelcomeMessage != welcome || len(config.Entities) < 3 {
		t.Fatalf("config=%+v error=%v", config, err)
	}
	runtime := NewBotRuntime(repo, service)
	before, err := runtime.Bindings(context.Background())
	if err != nil || len(before) != 0 {
		t.Fatal("unlinked bot appeared in runtime")
	}
	token := "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &token}); err != nil {
		t.Fatal(err)
	}
	bindings, err := runtime.Bindings(context.Background())
	if err != nil || len(bindings) != 1 || bindings[0].CompanyID != companyID || bindings[0].Token != token || runtime.Lookup(bindings[0].ServiceToken) != companyID {
		t.Fatal("runtime did not pick up a new admin binding")
	}
	clientID := uuid.New()
	if err := db.Exec("INSERT INTO clients(id,company_id,telegram_user_id,telegram_chat_id) VALUES (?,?,42,42),(?,?,42,42)", clientID, companyID, uuid.New(), otherID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO miniapp_sessions(token_hash,company_id,client_id,init_hash,bot_token_hash,created_at,expires_at)
 SELECT ?,company_id,?,?,bot_token_hash,now(),now()+interval '1 hour' FROM bot_configs WHERE company_id=?`, make([]byte, 32), clientID, make([]byte, 32), companyID).Error; err != nil {
		t.Fatal(err)
	}
	replacement := "987654321:ABCDEFGHIJKLMNOPQRSTUV"
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &replacement, ReplaceBot: true}); err != nil {
		t.Fatal(err)
	}
	var safe bool
	if err := db.Raw(`SELECT (SELECT revoked_at IS NOT NULL FROM miniapp_sessions WHERE company_id=?)
 AND (SELECT telegram_chat_id=0 FROM clients WHERE company_id=?)
 AND (SELECT telegram_chat_id=42 FROM clients WHERE company_id=?)`, companyID, companyID, otherID).Scan(&safe).Error; err != nil || !safe {
		t.Fatal("replacement isolation failed", err)
	}
	previousKey := bindings[0].ServiceToken
	bindings, err = runtime.Bindings(context.Background())
	if err != nil || len(bindings) != 1 || bindings[0].Token != replacement || runtime.Lookup(previousKey) != uuid.Nil {
		t.Fatal("replacement did not rotate worker credentials", err)
	}
	if err := db.Exec("UPDATE companies SET is_active=false WHERE id=?", companyID).Error; err != nil {
		t.Fatal(err)
	}
	if rows, err := runtime.Bindings(context.Background()); err != nil || len(rows) != 0 || runtime.Lookup(bindings[0].ServiceToken) != uuid.Nil {
		t.Fatal("disabled company retained bot access")
	}
	if err := db.Exec("UPDATE companies SET is_active=true WHERE id=?", companyID).Error; err != nil {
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

func TestCompanyScheduleAndSLAVersions(t *testing.T) {
	db := settingsTestDB(t)
	companyID, adminID, originalPolicyID := uuid.New(), uuid.New(), uuid.New()
	if err := db.Exec(`INSERT INTO companies(id, name) VALUES (?, 'Before')`, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'version-admin', 'unused', 'Admin', 'admin')`, adminID, companyID).Error; err != nil {
		t.Fatal(err)
	}
	for day := 1; day <= 7; day++ {
		if err := db.Exec(`INSERT INTO company_schedules(company_id, day_of_week, is_working_day, start_time, end_time, timezone)
			VALUES (?, ?, true, '09:00', '18:00', 'Europe/Moscow')`, companyID, day).Error; err != nil {
			t.Fatal(err)
		}
	}
	if err := db.Exec(`INSERT INTO company_sla_policies(id, company_id, version, frt_limit_minutes_l1, ttr_limit_minutes_l1,
		art_limit_minutes_l1, frt_limit_minutes_l2, ttr_limit_minutes_l2, art_limit_minutes_l2, is_active)
		VALUES (?, ?, 1, 15, 120, 10, 5, 60, 5, true)`, originalPolicyID, companyID).Error; err != nil {
		t.Fatal(err)
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	service, err := NewSettingsService(repo, &verifierStub{}, "test-secret", nil)
	if err != nil {
		t.Fatal(err)
	}
	admin := auth.Principal{User: auth.User{ID: adminID, CompanyID: &companyID, Role: auth.RoleAdmin}}
	name := "After"
	company, err := service.UpdateCompany(context.Background(), admin, CompanyPatch{Name: &name})
	if err != nil || company.Name != name {
		t.Fatalf("company=%+v error=%v", company, err)
	}
	before, err := service.GetSchedule(context.Background(), admin)
	if err != nil || len(before) != 7 || before[0].StartTime == nil || *before[0].StartTime != "09:00" {
		t.Fatalf("schedule=%+v error=%v", before, err)
	}
	start, end := "10:00", "17:00"
	updated, err := service.UpdateSchedule(context.Background(), admin, []SchedulePatch{{DayOfWeek: 1, IsWorkingDay: true, StartTime: &start, EndTime: &end}})
	if err != nil || len(updated) != 7 || *updated[0].StartTime != start {
		t.Fatalf("updated schedule=%+v error=%v", updated, err)
	}
	var snapshots []struct {
		Version  int
		Schedule string
	}
	if err := db.Raw(`SELECT version, schedule::text AS schedule FROM company_schedule_versions WHERE company_id = ? ORDER BY version`, companyID).Scan(&snapshots).Error; err != nil {
		t.Fatal(err)
	}
	if len(snapshots) != 2 || !strings.Contains(snapshots[0].Schedule, "09:00") || !strings.Contains(snapshots[1].Schedule, "10:00") {
		t.Fatalf("schedule snapshots=%+v", snapshots)
	}
	policy, err := service.UpdateSLA(context.Background(), admin, SLAPatch{FRTL1: 20, TTRL1: 130})
	if err != nil || policy.Version != 2 || policy.CreatedAt.IsZero() {
		t.Fatalf("new SLA=%+v error=%v", policy, err)
	}
	var oldActive bool
	if err := db.Raw(`SELECT is_active FROM company_sla_policies WHERE id = ?`, originalPolicyID).Scan(&oldActive).Error; err != nil {
		t.Fatal(err)
	}
	if oldActive {
		t.Fatal("old SLA policy is still active")
	}
	current, err := service.GetSLA(context.Background(), admin)
	if err != nil || current.ID != policy.ID || current.FRTL2 != 5 {
		t.Fatalf("active SLA=%+v error=%v", current, err)
	}
}

func TestDefaultSchedulePersistsWeekends(t *testing.T) {
	db := settingsTestDB(t)
	companyID := uuid.New()
	if err := db.Exec("INSERT INTO companies(id, name) VALUES (?, 'Schedule test')", companyID).Error; err != nil {
		t.Fatal(err)
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	if err := repo.CreateSchedule(ctx, companyID, defaultSchedule("Europe/Moscow")); err != nil {
		t.Fatal(err)
	}
	days, err := repo.Schedule(ctx, companyID)
	if err != nil || len(days) != 7 {
		t.Fatalf("schedule=%+v error=%v", days, err)
	}
	for _, day := range days {
		working := day.DayOfWeek <= 5
		if day.IsWorkingDay != working || (day.StartTime != nil) != working || (day.EndTime != nil) != working {
			t.Errorf("unexpected working hours: %+v", day)
		}
	}
}
