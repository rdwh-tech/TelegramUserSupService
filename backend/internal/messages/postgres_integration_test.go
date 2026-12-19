//go:build integration

package messages

import (
	"context"
	"fmt"
	"io"
	"net/url"
	"os"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/storage"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

func TestPostgresMessageHistoryIsTenantScoped(t *testing.T) {
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{})
	if err != nil {
		t.Fatal(err)
	}
	schema := "messages_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if err = admin.Exec(fmt.Sprintf(`CREATE SCHEMA %q`, schema)).Error; err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if e := admin.Exec(fmt.Sprintf(`DROP SCHEMA %q CASCADE`, schema)).Error; e != nil {
			t.Errorf("drop schema: %v", e)
		}
	})
	parsed, err := url.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	q := parsed.Query()
	q.Set("search_path", schema)
	parsed.RawQuery = q.Encode()
	db, err := gorm.Open(postgres.Open(parsed.String()), &gorm.Config{})
	if err != nil {
		t.Fatal(err)
	}
	if err = models.MigrateUp(db); err != nil {
		t.Fatal(err)
	}
	companyID, otherID, clientID, policyID, scheduleID, ticketID, operatorID := uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New()
	statements := []struct {
		sql  string
		args []any
	}{
		{`INSERT INTO companies(id, name) VALUES (?, 'Support'), (?, 'Other')`, []any{companyID, otherID}},
		{`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 123, 456)`, []any{clientID, companyID}},
		{`INSERT INTO company_sla_policies(id, company_id, version) VALUES (?, ?, 1)`, []any{policyID, companyID}},
		{`INSERT INTO company_schedule_versions(id, company_id, version, schedule) VALUES (?, ?, 1, '[]'::jsonb)`, []any{scheduleID, companyID}},
		{`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'message-operator', 'unused', 'Operator', 'operator_l1')`, []any{operatorID, companyID}},
		{`INSERT INTO tickets(id, company_id, client_id, assigned_operator_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, ?, 'in_progress', 'l1')`, []any{ticketID, companyID, clientID, operatorID, policyID, scheduleID}},
		{`INSERT INTO ticket_cycles(ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level, started_at) VALUES (?, 1, ?, ?, 'l1', now())`, []any{ticketID, policyID, scheduleID}},
	}
	for _, statement := range statements {
		if err = db.Exec(statement.sql, statement.args...).Error; err != nil {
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
	fileStore, err := storage.NewLocal(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	service.SetFileStore(fileStore)
	p := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	text := "👋 **Operator answer**"
	operatorMessage, err := service.SendOperatorWithFiles(context.Background(), p, ticketID, &text, nil, "md1")
	if err != nil {
		t.Fatal(err)
	}
	if err = service.Delivery(context.Background(), companyID, operatorMessage.ID, true, nil, nil); err != nil {
		t.Fatal(err)
	}
	fileMessage, err := service.SendOperatorWithFiles(context.Background(), p, ticketID, nil, []Upload{{FileName: "report.pdf", Data: []byte("%PDF-1.7\nbody")}}, "plain")
	if err != nil {
		t.Fatal(err)
	}
	attachment, stream, err := service.OpenWebAttachment(context.Background(), p, fileMessage.Attachments[0].ID)
	if err != nil {
		t.Fatal(err)
	}
	data, err := io.ReadAll(stream)
	_ = stream.Close()
	if err != nil || attachment.FileName != "report.pdf" || string(data) != "%PDF-1.7\nbody" {
		t.Fatalf("file: %+v %q %v", attachment, data, err)
	}
	clientText := "Client answer"
	result, err := service.CreateClient(context.Background(), companyID, ticketID, ClientInput{Type: "text", Content: &clientText, TelegramMessageID: 77})
	if err != nil || result.Duplicate {
		t.Fatalf("client message: %+v %v", result, err)
	}
	items, err := service.List(context.Background(), p, ticketID)
	if err != nil || len(items) != 3 || items[0].ID != operatorMessage.ID || len(items[0].Entities) < 3 || *items[0].Content != "👋 Operator answer" || items[1].ID != fileMessage.ID || items[2].ID != result.MessageID || len(items[1].Attachments) != 1 || items[0].DeliveryStatus != "delivered" {
		t.Fatalf("history: %+v %v", items, err)
	}
	if err = db.Exec(`UPDATE tickets SET status = 'closed', assigned_operator_id = NULL, last_operator_id = ? WHERE id = ?`, operatorID, ticketID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err = service.Rate(context.Background(), companyID, ticketID, 5, nil); err != nil {
		t.Fatal(err)
	}
	p.User.CompanyID = &otherID
	if _, err = service.List(context.Background(), p, ticketID); err != ErrNotFound {
		t.Fatalf("cross-tenant history: %v", err)
	}
	var events int64
	if err = db.Table("outbox_events").Where("aggregate_id = ?", ticketID).Count(&events).Error; err != nil || events != 7 {
		t.Fatalf("outbox: %d %v", events, err)
	}
}
