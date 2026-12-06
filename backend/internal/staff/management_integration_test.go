//go:build integration

package staff

import (
	"context"
	"errors"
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
	"gorm.io/gorm/logger"
)

func managementTestDB(t *testing.T) *gorm.DB {
	t.Helper()
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	if err != nil {
		t.Fatal(err)
	}
	schema := "staff_mgmt_" + strings.ReplaceAll(uuid.NewString(), "-", "")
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
	query := parsed.Query()
	query.Set("search_path", schema)
	parsed.RawQuery = query.Encode()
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

func TestManagementBlocksReassignsAndExcludesOperator(t *testing.T) {
	db := managementTestDB(t)
	companyID, adminID, operatorID := uuid.New(), uuid.New(), uuid.New()
	clientID, policyID, scheduleID, ticketID := uuid.New(), uuid.New(), uuid.New(), uuid.New()
	for _, statement := range []struct {
		sql  string
		args []any
	}{
		{`INSERT INTO companies(id, name) VALUES (?, 'Staff company')`, []any{companyID}},
		{`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'staff-admin', 'unused', 'Admin', 'admin')`, []any{adminID, companyID}},
		{`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'staff-operator', 'unused', 'Operator', 'operator_l1')`, []any{operatorID, companyID}},
		{`INSERT INTO user_sessions(user_id, refresh_token_hash, expires_at, last_activity_at) VALUES (?, 'test-session-hash', now() + interval '1 day', now())`, []any{operatorID}},
		{`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 13, 14)`, []any{clientID, companyID}},
		{`INSERT INTO company_sla_policies(id, company_id, version) VALUES (?, ?, 1)`, []any{policyID, companyID}},
		{`INSERT INTO company_schedule_versions(id, company_id, version, schedule) VALUES (?, ?, 1, '[]'::jsonb)`, []any{scheduleID, companyID}},
		{`INSERT INTO tickets(id, company_id, client_id, assigned_operator_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, ?, 'in_progress', 'l1')`, []any{ticketID, companyID, clientID, operatorID, policyID, scheduleID}},
	} {
		if err := db.Exec(statement.sql, statement.args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	service, err := NewManagementService(repo, nil)
	if err != nil {
		t.Fatal(err)
	}
	principal := auth.Principal{User: auth.User{ID: adminID, CompanyID: &companyID, Role: auth.RoleAdmin}}
	otherCompanyID, otherOperatorID := uuid.New(), uuid.New()
	if err := db.Exec(`INSERT INTO companies(id, name) VALUES (?, 'Other')`, otherCompanyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'other-staff-operator', 'unused', 'Other', 'operator_l1')`, otherOperatorID, otherCompanyID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.Get(context.Background(), principal, otherOperatorID); !errors.Is(err, ErrMemberNotFound) {
		t.Fatalf("cross-company get error=%v", err)
	}
	if _, err := service.SetBlocked(context.Background(), principal, otherOperatorID, true); !errors.Is(err, ErrMemberNotFound) {
		t.Fatalf("cross-company block error=%v", err)
	}
	staff, err := service.List(context.Background(), principal)
	if err != nil || len(staff) != 2 || staff[1].ActiveTicketID == nil {
		t.Fatalf("staff=%+v error=%v", staff, err)
	}
	blocked, err := service.SetBlocked(context.Background(), principal, operatorID, true)
	if err != nil || !blocked.IsBlocked || blocked.ActiveTicketID != nil {
		t.Fatalf("blocked=%+v error=%v", blocked, err)
	}
	var ticket struct {
		Status             string
		AssignedOperatorID *uuid.UUID
	}
	if err := db.Raw(`SELECT status::text, assigned_operator_id FROM tickets WHERE id = ?`, ticketID).Scan(&ticket).Error; err != nil {
		t.Fatal(err)
	}
	if ticket.Status != "new" || ticket.AssignedOperatorID != nil {
		t.Fatalf("released ticket=%+v", ticket)
	}
	var revoked bool
	if err := db.Raw(`SELECT is_revoked FROM user_sessions WHERE user_id = ?`, operatorID).Scan(&revoked).Error; err != nil {
		t.Fatal(err)
	}
	if !revoked {
		t.Fatal("operator session was not revoked")
	}
	var historyCount, eventCount int64
	if err := db.Raw(`SELECT count(*) FROM ticket_status_history WHERE ticket_id = ? AND trigger_type = 'system_reassign'`, ticketID).Scan(&historyCount).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Raw(`SELECT count(*) FROM outbox_events WHERE aggregate_id = ?`, ticketID).Scan(&eventCount).Error; err != nil {
		t.Fatal(err)
	}
	if historyCount != 1 || eventCount != 2 {
		t.Fatalf("history=%d events=%d", historyCount, eventCount)
	}
	if _, err := service.SetBlocked(context.Background(), principal, operatorID, false); err != nil {
		t.Fatal(err)
	}
	changed, err := service.SetRole(context.Background(), principal, operatorID, auth.RoleOperatorL2)
	if err != nil || changed.Role != auth.RoleOperatorL2 {
		t.Fatalf("role=%+v error=%v", changed, err)
	}
	l2ClientID, l2TicketID := uuid.New(), uuid.New()
	if err := db.Exec(`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 15, 16)`, l2ClientID, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO tickets(id, company_id, client_id, assigned_operator_id, sla_policy_id, schedule_version_id, status, escalation_level)
		VALUES (?, ?, ?, ?, ?, ?, 'waiting_client', 'l2')`, l2TicketID, companyID, l2ClientID, operatorID, policyID, scheduleID).Error; err != nil {
		t.Fatal(err)
	}
	if err := service.Exclude(context.Background(), principal, operatorID); err != nil {
		t.Fatal(err)
	}
	if err := db.Raw(`SELECT status::text, assigned_operator_id FROM tickets WHERE id = ?`, l2TicketID).Scan(&ticket).Error; err != nil {
		t.Fatal(err)
	}
	if ticket.Status != "in_progress" || ticket.AssignedOperatorID != nil {
		t.Fatalf("released L2 ticket=%+v", ticket)
	}
	var user struct {
		CompanyID *uuid.UUID
		Role      string
	}
	if err := db.Raw(`SELECT company_id, role::text FROM users WHERE id = ?`, operatorID).Scan(&user).Error; err != nil {
		t.Fatal(err)
	}
	if user.CompanyID != nil || user.Role != "unassigned_operator" {
		t.Fatalf("excluded user=%+v", user)
	}
}
