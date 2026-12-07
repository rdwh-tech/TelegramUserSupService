//go:build integration

package staff

import (
	"context"
	"fmt"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

func TestInvitationEventIsAtomicAndRestricted(t *testing.T) {
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{})
	if err != nil {
		t.Fatal(err)
	}
	schema := "staff_realtime_" + strings.ReplaceAll(uuid.NewString(), "-", "")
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
	companyID, adminID, operatorID := uuid.New(), uuid.New(), uuid.New()
	for _, statement := range []struct {
		sql  string
		args []any
	}{
		{`INSERT INTO companies(id, name) VALUES (?, 'Support')`, []any{companyID}},
		{`INSERT INTO users(id, company_id, login, password_hash, full_name, role) VALUES (?, ?, 'admin-realtime', 'unused', 'Admin', 'admin')`, []any{adminID, companyID}},
		{`INSERT INTO users(id, login, password_hash, full_name, role) VALUES (?, 'operator-realtime', 'unused', 'Operator', 'unassigned_operator')`, []any{operatorID}},
	} {
		if err = db.Exec(statement.sql, statement.args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	invitation := Invitation{ID: uuid.New(), CompanyID: companyID, OperatorID: operatorID, RoleToAssign: InvitationRoleL1, Status: InvitationPending, CreatedAt: time.Now().UTC()}
	err = repo.WithinTransaction(context.Background(), func(tx Repository) error {
		if e := tx.CreateInvitation(context.Background(), invitation, adminID, nil, invitation.CreatedAt); e != nil {
			return e
		}
		return tx.EmitInvitation(context.Background(), invitation)
	})
	if err != nil {
		t.Fatal(err)
	}
	var count int64
	if err = db.Table("outbox_events").Where("aggregate_id = ? AND event_type = 'operator.invited'", invitation.ID).Count(&count).Error; err != nil || count != 1 {
		t.Fatalf("invitation event: %d %v", count, err)
	}
	err = database.WithinAuth(context.Background(), db, func(tx *gorm.DB) error {
		return tx.Exec(`INSERT INTO outbox_events(id, company_id, aggregate_type, aggregate_id, sequence, event_type, routing_key, correlation_id, payload, occurred_at)
			VALUES (?, ?, 'ticket', ?, 1, 'ticket.created', 'analytics.ticket.created', ?, '{}'::jsonb, now())`, uuid.New(), companyID, uuid.New(), uuid.New()).Error
	})
	if err == nil {
		t.Fatal("onboarding role inserted arbitrary event")
	}
}
