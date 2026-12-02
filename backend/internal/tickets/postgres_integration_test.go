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
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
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
	companyID, otherID, clientID, secondClientID, policyID, scheduleID, ticketID, escalatedID, operatorID := uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New()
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
		{`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'operator-test', 'unused', 'Operator', 'operator_l1')`, []any{operatorID, companyID}},
		{`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, 'new', 'l1')`, []any{ticketID, companyID, clientID, policyID, scheduleID}},
		{`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, 'in_progress', 'l2')`, []any{escalatedID, companyID, secondClientID, policyID, scheduleID}},
		{`INSERT INTO ticket_cycles(ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level, started_at) VALUES (?, 1, ?, ?, 'l1', now())`, []any{ticketID, policyID, scheduleID}},
		{`INSERT INTO ticket_cycles(ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level, started_at) VALUES (?, 1, ?, ?, 'l2', now())`, []any{escalatedID, policyID, scheduleID}},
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
	service, err := NewService(repo, nil)
	if err != nil {
		t.Fatal(err)
	}
	principal := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	assigned, err := service.Assign(context.Background(), principal, ticketID)
	if err != nil {
		t.Fatal(err)
	}
	if assigned.Status != "in_progress" || assigned.AssignedOperatorID == nil || *assigned.AssignedOperatorID != operatorID {
		t.Fatalf("assignment result: %+v", assigned)
	}
	var historyCount, eventCount int64
	if err := db.Raw(`SELECT count(*) FROM ticket_status_history WHERE ticket_id = ? AND trigger_type = 'operator_take'`, ticketID).Scan(&historyCount).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Raw(`SELECT count(*) FROM outbox_events WHERE aggregate_id = ?`, ticketID).Scan(&eventCount).Error; err != nil {
		t.Fatal(err)
	}
	if historyCount != 1 || eventCount != 3 {
		t.Fatalf("assignment history=%d outbox=%d, want 1 and 3", historyCount, eventCount)
	}
	if _, err := service.Assign(context.Background(), principal, escalatedID); err != ErrActiveExists {
		t.Fatalf("busy operator assignment error=%v", err)
	}
	if _, err := service.Escalate(context.Background(), principal, ticketID, nil); err != nil {
		t.Fatal(err)
	}
	var level string
	var escalatedAt *string
	if err := db.Raw(`SELECT escalation_level::text, escalated_at::text FROM ticket_cycles WHERE ticket_id = ? AND cycle_number = 1`, ticketID).Row().Scan(&level, &escalatedAt); err != nil {
		t.Fatal(err)
	}
	if level != "l2" || escalatedAt == nil {
		t.Fatalf("escalated cycle: level=%s at=%v", level, escalatedAt)
	}
	var afterEscalation int64
	if err := db.Raw(`SELECT count(*) FROM outbox_events WHERE aggregate_id = ?`, ticketID).Scan(&afterEscalation).Error; err != nil {
		t.Fatal(err)
	}
	if afterEscalation != 6 {
		t.Fatalf("outbox after escalation=%d, want 6", afterEscalation)
	}
	rollbackClientID, rollbackTicketID := uuid.New(), uuid.New()
	if err := db.Exec(`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 5, 6)`, rollbackClientID, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, 'new', 'l1')`, rollbackTicketID, companyID, rollbackClientID, policyID, scheduleID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.Assign(context.Background(), principal, rollbackTicketID); err != nil {
		t.Fatal(err)
	}
	if _, err := service.Escalate(context.Background(), principal, rollbackTicketID, nil); err != ErrNotFound {
		t.Fatalf("missing cycle escalation error=%v", err)
	}
	var rollbackStatus, rollbackLevel string
	var rollbackOwner *uuid.UUID
	if err := db.Raw(`SELECT status::text, escalation_level::text, assigned_operator_id FROM tickets WHERE id = ?`, rollbackTicketID).Row().Scan(&rollbackStatus, &rollbackLevel, &rollbackOwner); err != nil {
		t.Fatal(err)
	}
	if rollbackStatus != "in_progress" || rollbackLevel != "l1" || rollbackOwner == nil || *rollbackOwner != operatorID {
		t.Fatalf("escalation was not rolled back: status=%s level=%s owner=%v", rollbackStatus, rollbackLevel, rollbackOwner)
	}
	l2ID := uuid.New()
	if err := db.Exec(`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'operator-l2', 'unused', 'L2', 'operator_l2')`, l2ID, companyID).Error; err != nil {
		t.Fatal(err)
	}
	l2Principal := auth.Principal{User: auth.User{ID: l2ID, CompanyID: &companyID, Role: auth.RoleOperatorL2}}
	if _, err := service.Assign(context.Background(), l2Principal, ticketID); err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO ticket_ratings(ticket_id, score, rated_at) VALUES (?, 5, now())`, ticketID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.Close(context.Background(), l2Principal, ticketID, nil); err != nil {
		t.Fatal(err)
	}
	var closedAt *string
	var closedBy *uuid.UUID
	if err := db.Raw(`SELECT closed_at::text, closed_by_user_id FROM ticket_cycles WHERE ticket_id = ? AND cycle_number = 1`, ticketID).Row().Scan(&closedAt, &closedBy); err != nil {
		t.Fatal(err)
	}
	if closedAt == nil || closedBy == nil || *closedBy != l2ID {
		t.Fatalf("closed cycle: at=%v by=%v", closedAt, closedBy)
	}
	var requestRating bool
	if err := db.Raw(`SELECT (payload->>'request_rating')::boolean FROM outbox_events WHERE aggregate_id = ? AND event_type = 'ticket.closed'`, ticketID).Row().Scan(&requestRating); err != nil {
		t.Fatal(err)
	}
	if requestRating {
		t.Fatal("rated ticket requested another rating")
	}
}
