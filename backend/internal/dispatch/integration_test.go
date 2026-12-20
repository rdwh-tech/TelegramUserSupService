//go:build integration

package dispatch

import (
	"context"
	"fmt"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"
)

func dispatchDB(t *testing.T) *gorm.DB {
	t.Helper()
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	if err != nil {
		t.Fatal(err)
	}
	schema := "dispatch_" + strings.ReplaceAll(uuid.NewString(), "-", "")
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
func setup(t *testing.T) (*Service, Actor, Actor, *time.Time) {
	db := dispatchDB(t)
	co := uuid.New()
	admin := Actor{co, uuid.New(), "admin"}
	op := Actor{co, uuid.New(), "operator_l1"}
	if err := db.Exec("INSERT INTO companies(id,name) VALUES(?,'test')", co).Error; err != nil {
		t.Fatal(err)
	}
	for _, a := range []Actor{admin, op} {
		if err := db.Exec("INSERT INTO users(id,company_id,role,login,password_hash,full_name) VALUES(?,?,?,?, 'x','test')", a.ID, co, a.Role, a.Role).Error; err != nil {
			t.Fatal(err)
		}
	}
	now := time.Now().UTC().Truncate(time.Microsecond).Add(time.Minute)
	s := New(db)
	s.clock = func() time.Time { return now }
	return s, admin, op, &now
}
func TestPresence(t *testing.T) {
	s, admin, op, clock := setup(t)
	ctx := context.Background()
	rows, err := s.Operators(ctx, admin)
	if err != nil || len(rows) != 1 || rows[0].Online || rows[0].Availability != "off_shift" {
		t.Fatal(rows, err)
	}
	if _, err = s.Settings(ctx, op, "auto", 1); err != Denied {
		t.Fatal(err)
	}
	if _, err = s.Settings(ctx, admin, "auto", 1); err != nil {
		t.Fatal(err)
	}
	if _, err = s.Settings(ctx, admin, "manual", 1); err != Conflict {
		t.Fatal(err)
	}
	d, err := s.Desk(ctx, op, false, "available", 1)
	if err != nil || d.Presence.Version != 2 || !d.Presence.Online {
		t.Fatal(d, err)
	}
	d, err = s.Desk(ctx, op, true, "", 0)
	if err != nil || d.Presence.Version != 2 {
		t.Fatal(d, err)
	}
	*clock = clock.Add(45 * time.Second)
	d, err = s.Desk(ctx, op, true, "", 0)
	if err != nil || d.Presence.Version != 3 || d.Presence.Availability != "break" {
		t.Fatal(d, err)
	}
	if _, err = s.Desk(ctx, op, false, "lunch", 2); err != Conflict {
		t.Fatal(err)
	}
}
