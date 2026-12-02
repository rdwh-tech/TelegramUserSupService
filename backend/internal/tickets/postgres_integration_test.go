//go:build integration

package tickets

import (
	"context"
	"fmt"
	"net/url"
	"os"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

func TestPostgresRepositoryScopesQueueAndLoadsClient(t *testing.T) {
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{})
	if err != nil {
		t.Fatal(err)
	}
	schema := "tickets_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if err := admin.Exec(fmt.Sprintf(`CREATE SCHEMA %q`, schema)).Error; err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := admin.Exec(fmt.Sprintf(`DROP SCHEMA %q CASCADE`, schema)).Error; err != nil {
			t.Errorf("drop schema: %v", err)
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
	if err := models.MigrateUp(db); err != nil {
		t.Fatal(err)
	}
	companyID, otherID, clientID, secondClientID, policyID, scheduleID, ticketID, escalatedID := uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New()
	for _, id := range []uuid.UUID{companyID, otherID} {
		if err := db.Exec(`INSERT INTO companies(id, name) VALUES (?, 'Test')`, id).Error; err != nil {
			t.Fatal(err)
		}
	}
	for _, statement := range []struct {
		sql  string
		args []any
	}{
		{`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 1, 2)`, []any{clientID, companyID}},
		{`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 3, 4)`, []any{secondClientID, companyID}},
		{`INSERT INTO company_sla_policies(id, company_id, version) VALUES (?, ?, 1)`, []any{policyID, companyID}},
		{`INSERT INTO company_schedule_versions(id, company_id, version, schedule) VALUES (?, ?, 1, '[]'::jsonb)`, []any{scheduleID, companyID}},
		{`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, 'new', 'l1')`, []any{ticketID, companyID, clientID, policyID, scheduleID}},
		{`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, 'in_progress', 'l2')`, []any{escalatedID, companyID, secondClientID, policyID, scheduleID}},
	} {
		if err := db.Exec(statement.sql, statement.args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		company uuid.UUID
		count   int
	}{{companyID, 1}, {otherID, 0}} {
		err := repo.WithinCompany(context.Background(), test.company, func(tx Repository) error {
			rows, err := tx.ListQueue(context.Background(), test.company, "l1")
			if err != nil {
				return err
			}
			if len(rows) != test.count {
				t.Fatalf("company %s: got %d tickets, want %d", test.company, len(rows), test.count)
			}
			if test.count == 1 && (rows[0].ID != ticketID || rows[0].Client.ID != clientID || rows[0].Client.CreatedAt.IsZero()) {
				t.Fatalf("incorrect ticket/client mapping: %+v", rows[0])
			}
			return nil
		})
		if err != nil {
			t.Fatal(err)
		}
	}
	if err := repo.WithinCompany(context.Background(), companyID, func(tx Repository) error {
		rows, err := tx.ListQueue(context.Background(), companyID, "l2")
		if err != nil {
			return err
		}
		if len(rows) != 1 || rows[0].ID != escalatedID {
			t.Fatalf("escalated ticket missing from L2 queue: %+v", rows)
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
}
