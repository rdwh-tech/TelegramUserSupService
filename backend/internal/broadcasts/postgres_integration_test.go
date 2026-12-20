//go:build integration

package broadcasts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

func broadcastTestDB(t *testing.T) *gorm.DB {
	t.Helper()
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{})
	if err != nil {
		t.Fatal(err)
	}
	schema := "broadcasts_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if err = admin.Exec(fmt.Sprintf(`CREATE SCHEMA %q`, schema)).Error; err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if e := admin.Exec(fmt.Sprintf(`DROP SCHEMA %q CASCADE`, schema)).Error; e != nil {
			t.Errorf("drop schema: %v", e)
		}
		if sqlDB, e := admin.DB(); e == nil {
			_ = sqlDB.Close()
		}
	})
	parsed, err := url.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	query := parsed.Query()
	query.Set("search_path", schema)
	parsed.RawQuery = query.Encode()
	db, err := gorm.Open(postgres.Open(parsed.String()), &gorm.Config{})
	if err != nil {
		t.Fatal(err)
	}
	if err = models.MigrateUp(db); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if sqlDB, e := db.DB(); e == nil {
			_ = sqlDB.Close()
		}
	})
	return db
}

func TestPostgresCampaignSnapshotProgressAndIsolation(t *testing.T) {
	db := broadcastTestDB(t)
	companyID, otherID, adminID := uuid.New(), uuid.New(), uuid.New()
	firstID, secondID, otherClientID := uuid.New(), uuid.New(), uuid.New()
	statements := []struct {
		query string
		args  []any
	}{
		{`INSERT INTO companies(id, name) VALUES (?, 'Support'), (?, 'Other')`, []any{companyID, otherID}},
		{`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'broadcast-admin', 'unused', 'Admin', 'admin')`, []any{adminID, companyID}},
		{`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 1, 101), (?, ?, 2, 102), (?, ?, 3, 103)`,
			[]any{firstID, companyID, secondID, companyID, otherClientID, otherID}},
	}
	for _, statement := range statements {
		if err := db.Exec(statement.query, statement.args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	service, err := NewService(repo, nil)
	if err != nil {
		t.Fatal(err)
	}
	principal := admin(companyID)
	principal.User.ID = adminID
	key := uuid.New()
	campaign, created, err := service.Create(context.Background(), principal, key, "**Important update**", "md1")
	if err != nil || !created || campaign.TotalRecipients != 2 {
		t.Fatalf("campaign: %+v created=%v err=%v", campaign, created, err)
	}
	if err = db.Exec(`UPDATE clients SET telegram_chat_id = 999 WHERE id = ?`, firstID).Error; err != nil {
		t.Fatal(err)
	}
	if err = db.Exec(`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 4, 104)`, uuid.New(), companyID).Error; err != nil {
		t.Fatal(err)
	}
	page, err := service.Recipients(context.Background(), companyID, campaign.ID, "", 500)
	if err != nil || len(page.Items) != 2 || page.NextCursor != nil {
		t.Fatalf("snapshot page: %+v %v", page, err)
	}
	firstPage, err := service.Recipients(context.Background(), companyID, campaign.ID, "", 1)
	if err != nil || len(firstPage.Items) != 1 || firstPage.NextCursor == nil {
		t.Fatalf("first cursor page: %+v %v", firstPage, err)
	}
	lastPage, err := service.Recipients(context.Background(), companyID, campaign.ID, *firstPage.NextCursor, 1)
	if err != nil || len(lastPage.Items) != 1 || lastPage.NextCursor != nil || lastPage.Items[0].ClientID == firstPage.Items[0].ClientID {
		t.Fatalf("last cursor page: %+v %v", lastPage, err)
	}
	for _, recipient := range page.Items {
		if recipient.ClientID == firstID && recipient.TelegramChatID != 101 {
			t.Fatalf("snapshot changed with client: %+v", recipient)
		}
	}
	if _, err = service.Recipients(context.Background(), otherID, campaign.ID, "", 500); !errors.Is(err, ErrNotFound) {
		t.Fatalf("other tenant read campaign: %v", err)
	}
	if err = service.Progress(context.Background(), otherID, campaign.ID, 1, 0, false); !errors.Is(err, ErrNotFound) {
		t.Fatalf("other tenant updated campaign: %v", err)
	}
	if err = database.WithinCompany(context.Background(), db, otherID, func(tx *gorm.DB) error {
		return tx.Exec(`INSERT INTO broadcast_recipients(campaign_id, company_id, client_id, telegram_chat_id)
			VALUES (?, ?, ?, 555)`, campaign.ID, companyID, uuid.New()).Error
	}); err == nil {
		t.Fatal("other tenant inserted recipient into campaign")
	}
	if _, _, conflict := service.Create(context.Background(), principal, key, "Important update", "plain"); !errors.Is(conflict, ErrConflict) {
		t.Fatalf("expected format conflict: %v", conflict)
	}
	replayed, created, err := service.Create(context.Background(), principal, key, "**Important update**", "md1")
	if err != nil || created || replayed.ID != campaign.ID {
		t.Fatalf("replay: %+v created=%v err=%v", replayed, created, err)
	}
	if err = service.Progress(context.Background(), companyID, campaign.ID, 1, 0, false); err != nil {
		t.Fatal(err)
	}
	if err = service.Progress(context.Background(), companyID, campaign.ID, 2, 0, true); err != nil {
		t.Fatal(err)
	}
	if err = service.Progress(context.Background(), companyID, campaign.ID, 1, 0, true); err != nil {
		t.Fatal(err)
	}
	final, err := service.Get(context.Background(), principal, campaign.ID)
	if err != nil || final.Status != "completed" || final.SentCount != 2 || final.CompletedAt == nil {
		t.Fatalf("progress: %+v %v", final, err)
	}
	var events []struct {
		RoutingKey string
		Payload    []byte
	}
	if err = db.Raw(`SELECT routing_key, payload FROM outbox_events WHERE aggregate_id = ?`, campaign.ID).Scan(&events).Error; err != nil {
		t.Fatal(err)
	}
	if len(events) != 1 || events[0].RoutingKey != "bot."+companyID.String()+".broadcast.requested" {
		t.Fatalf("requested events: %+v", events)
	}
	var payload struct {
		Total    int              `json:"total_recipients"`
		Text     string           `json:"message_text"`
		Entities []map[string]any `json:"entities"`
	}
	if err = json.Unmarshal(events[0].Payload, &payload); err != nil || payload.Total != 2 || payload.Text != "Important update" || len(payload.Entities) != 1 || payload.Entities[0]["type"] != "bold" {
		t.Fatalf("event payload: %+v %v", payload, err)
	}
}

func TestConcurrentCampaignCreationReusesRequestKey(t *testing.T) {
	db := broadcastTestDB(t)
	companyID, adminID, key := uuid.New(), uuid.New(), uuid.New()
	if err := db.Exec(`INSERT INTO companies(id, name) VALUES (?, 'Concurrent')`, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO users(id, company_id, login, password_hash, full_name, role)
		VALUES (?, ?, 'concurrent-admin', 'unused', 'Admin', 'admin')`, adminID, companyID).Error; err != nil {
		t.Fatal(err)
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	service, err := NewService(repo, nil)
	if err != nil {
		t.Fatal(err)
	}
	principal := admin(companyID)
	principal.User.ID = adminID
	type result struct {
		campaign Campaign
		created  bool
		err      error
	}
	started := make(chan struct{})
	results := make(chan result, 2)
	for i := 0; i < 2; i++ {
		go func() {
			<-started
			campaign, created, err := service.Create(context.Background(), principal, key, "Only once", "plain")
			results <- result{campaign, created, err}
		}()
	}
	close(started)
	first, second := <-results, <-results
	if first.err != nil || second.err != nil || first.campaign.ID != second.campaign.ID || first.created == second.created {
		t.Fatalf("concurrent requests: %+v %+v", first, second)
	}
	var count int64
	if err := db.Table("outbox_events").Where("aggregate_id = ? AND event_type = 'broadcast.requested'", first.campaign.ID).Count(&count).Error; err != nil || count != 1 {
		t.Fatalf("concurrent outbox events: %d %v", count, err)
	}
}
