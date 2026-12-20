//go:build integration

package dispatch

import (
	"context"
	"fmt"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
	"log/slog"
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

func seedQueue(t *testing.T, s *Service, a Actor, n int) {
	t.Helper()
	policy, schedule := uuid.New(), uuid.New()
	insert := func(q string, args ...any) {
		if err := s.db.Exec(q, args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	insert("INSERT INTO company_sla_policies(id,company_id) VALUES(?,?)", policy, a.Company)
	insert("INSERT INTO company_schedule_versions(id,company_id,version,schedule) VALUES(?,?,1,'[]')", schedule, a.Company)
	for i := 1; i <= n; i++ {
		id, client := uuid.New(), uuid.New()
		insert("INSERT INTO clients(id,company_id,telegram_user_id,telegram_chat_id) VALUES(?,?,?,?)", client, a.Company, i, i)
		insert("INSERT INTO tickets(id,company_id,client_id,sla_policy_id,schedule_version_id,status,escalation_level,created_at) VALUES(?,?,?,?,?,'new','l1',?)", id, a.Company, client, policy, schedule, s.clock().Add(time.Duration(i-10)*time.Second))
		insert("INSERT INTO ticket_cycles(ticket_id,cycle_number,sla_policy_id,schedule_version_id,escalation_level,started_at) VALUES(?,1,?,?,'l1',now())", id, policy, schedule)
	}
}
func TestConcurrentWorkersCooldownAndTimeout(t *testing.T) {
	s, admin, op, clock := setup(t)
	ctx := context.Background()
	seedQueue(t, s, admin, 3)
	if _, err := s.Settings(ctx, admin, "auto", 1); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Desk(ctx, op, false, "available", 1); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 3; i++ {
		results := make(chan bool, 2)
		for j := 0; j < 2; j++ {
			go func() {
				made, err := s.Step(ctx, admin.Company)
				if err != nil {
					t.Error(err)
				}
				results <- made
			}()
		}
		if a, b := <-results, <-results; a == b {
			t.Fatal("expected one winner", i)
		}
		d, err := s.Desk(ctx, op, false, "", 0)
		if err != nil || d.Offer == nil || d.Offer.CanSkip != (i < 2) || d.Presence.SkipsUsed != i || d.Offer.TicketNumber != int64(i+1) {
			t.Fatal(i, d, err)
		}
		id, key := d.Offer.ID, uuid.New()
		first, err := s.Decide(ctx, op, key, id, false)
		if i < 2 {
			if err != nil || first.Outcome != "skipped" {
				t.Fatal(first, err)
			}
			replay, err := s.Decide(ctx, op, key, id, false)
			if err != nil || !replay.DecidedAt.Equal(first.DecidedAt) {
				t.Fatal(replay, err)
			}
			if _, err = s.Decide(ctx, op, uuid.New(), id, false); err != Fault("OFFER_RESOLVED") {
				t.Fatal(err)
			}
		} else {
			if err != Fault("SKIP_LIMIT_REACHED") {
				t.Fatal(err)
			}
			*clock = d.Offer.ExpiresAt
			if _, err = s.Decide(ctx, op, uuid.New(), id, true); err != Fault("OFFER_EXPIRED") {
				t.Fatal(err)
			}
			d, err = s.Desk(ctx, op, true, "", 0)
			if err != nil || d.Offer != nil || d.Presence.Availability != "break" || d.Presence.SkipsUsed != 2 {
				t.Fatal(d, err)
			}
		}
	}
	var count int
	if err := s.db.Raw("SELECT count(*) FROM outbox_events WHERE routing_key='analytics.dispatch.offer_resolved'").Scan(&count).Error; err != nil || count != 3 {
		t.Fatal(count, err)
	}
}

func TestCancellationPenaltiesAndCooldown(t *testing.T) {
	s, admin, op, clock := setup(t)
	ctx := context.Background()
	seedQueue(t, s, admin, 1)
	if _, err := s.Settings(ctx, admin, "auto", 1); err != nil {
		t.Fatal(err)
	}
	get := func(status string, version int64) Desk {
		t.Helper()
		d, err := s.Desk(ctx, op, true, status, version)
		if err != nil {
			t.Fatal(err)
		}
		return d
	}
	step := func(expected bool) {
		t.Helper()
		if made, err := s.Step(ctx, admin.Company); err != nil || made != expected {
			t.Fatal(made, err)
		}
	}
	get("available", 1)
	step(true)
	d := get("", 0)
	if d.Offer == nil {
		t.Fatal("missing reservation")
	}
	if _, err := s.Settings(ctx, admin, "manual", 2); err != nil {
		t.Fatal(err)
	}
	d = get("", 0)
	if d.Offer != nil || d.Presence.SkipsUsed != 0 {
		t.Fatal(d)
	}
	if _, err := s.Settings(ctx, admin, "auto", 3); err != nil {
		t.Fatal(err)
	}
	for i := 1; i <= 3; i++ {
		step(true)
		d = get("", 0)
		d = get("lunch", d.Presence.Version)
		if d.Offer != nil || d.Presence.SkipsUsed != min(i, 2) {
			t.Fatal(d)
		}
		get("available", d.Presence.Version)
		step(false)
		*clock = clock.Add(30 * time.Second)
		get("", 0)
		*clock = clock.Add(30 * time.Second)
	}
}

func TestLogoutOnlyDisconnectsLastSession(t *testing.T) {
	s, _, op, _ := setup(t)
	ctx := context.Background()
	if _, err := s.Desk(ctx, op, false, "available", 1); err != nil {
		t.Fatal(err)
	}
	sessions := []uuid.UUID{uuid.New(), uuid.New()}
	for _, id := range sessions {
		if err := s.db.Exec("INSERT INTO user_sessions(id,user_id,refresh_token_hash,expires_at,last_activity_at) VALUES(?,?,?,now()+interval '1 hour',now())", id, op.ID, id.String()).Error; err != nil {
			t.Fatal(err)
		}
	}
	for i, id := range sessions {
		if err := database.WithinAuth(ctx, s.db, func(tx *gorm.DB) error {
			if err := tx.Exec("UPDATE user_sessions SET is_revoked=true WHERE id=?", id).Error; err != nil {
				return err
			}
			return Logout(tx, id)
		}); err != nil {
			t.Fatal(err)
		}
		d, err := s.Desk(ctx, op, false, "", 0)
		if err != nil || d.Presence.Online != (i == 0) || i == 1 && d.Presence.Availability != "break" {
			t.Fatal(d, err)
		}
	}
}

func TestWorkerRecoveryAndStop(t *testing.T) {
	s, admin, op, _ := setup(t)
	seedQueue(t, s, admin, 1)
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	if _, err := s.Settings(ctx, admin, "auto", 1); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Desk(ctx, op, false, "available", 1); err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() { defer close(done); s.Run(ctx, slog.Default()) }()
	for {
		d, err := s.Desk(ctx, op, false, "", 0)
		if err != nil {
			cancel()
			<-done
			t.Fatal(err)
		}
		if d.Offer != nil {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("worker did not stop")
	}
}

func TestRejectInvalidAndForeignCommands(t *testing.T) {
	s, admin, op, _ := setup(t)
	ctx := context.Background()
	check := func(got, want error) {
		t.Helper()
		if got != want {
			t.Fatalf("got %v want %v", got, want)
		}
	}
	_, err := s.Settings(ctx, admin, "random", 1)
	check(err, Invalid)
	_, err = s.Desk(ctx, op, false, "unknown", 1)
	check(err, Invalid)
	_, err = s.Desk(ctx, admin, true, "", 0)
	check(err, Denied)
	_, err = s.Operators(ctx, op)
	check(err, Denied)
	foreign := op
	foreign.Company = uuid.New()
	_, err = s.Desk(ctx, foreign, true, "", 0)
	check(err, Denied)
	_, err = s.Release(ctx, admin, uuid.New(), uuid.New(), uuid.New(), " ")
	check(err, Invalid)
	_, err = s.Release(ctx, admin, uuid.New(), uuid.New(), uuid.New(), "test")
	check(err, NotFound)
	_, err = s.Decide(ctx, op, uuid.Nil, uuid.New(), false)
	check(err, Invalid)
	_, err = s.Decide(ctx, op, uuid.New(), uuid.New(), false)
	check(err, NotFound)
	_, err = s.Settings(ctx, op, "", 0)
	check(err, nil)
	_, err = s.Settings(ctx, admin, "manual", 1)
	check(err, nil)
	if made, err := s.Step(ctx, admin.Company); err != nil || made {
		t.Fatal(made, err)
	}
}

func TestTwoTabsAndImmediateHandoff(t *testing.T) {
	s, admin, first, _ := setup(t)
	ctx := context.Background()
	seedQueue(t, s, admin, 1)
	if _, err := s.Settings(ctx, admin, "auto", 1); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Desk(ctx, first, false, "available", 1); err != nil {
		t.Fatal(err)
	}
	if made, err := s.Step(ctx, admin.Company); err != nil || !made {
		t.Fatal(err)
	}
	current, err := s.Desk(ctx, first, false, "", 0)
	if err != nil || current.Offer == nil {
		t.Fatal(err)
	}
	second := Actor{admin.Company, uuid.New(), "operator_l1"}
	if err = s.db.Exec("INSERT INTO users(id,company_id,role,login,password_hash,full_name) VALUES(?,?,'operator_l1','second','x','Second')", second.ID, second.Company).Error; err != nil {
		t.Fatal(err)
	}
	if _, err = s.Desk(ctx, second, false, "available", 1); err != nil {
		t.Fatal(err)
	}
	if _, err = s.Decide(ctx, second, uuid.New(), current.Offer.ID, false); err != NotFound {
		t.Fatal(err)
	}
	start := make(chan struct{})
	results := make(chan error, 2)
	for i := 0; i < 2; i++ {
		go func() { <-start; _, e := s.Decide(ctx, first, uuid.New(), current.Offer.ID, false); results <- e }()
	}
	close(start)
	a, b := <-results, <-results
	if !(a == nil && b == Fault("OFFER_RESOLVED") || a == Fault("OFFER_RESOLVED") && b == nil) {
		t.Fatal(a, b)
	}
	if made, err := s.Step(ctx, admin.Company); err != nil || !made {
		t.Fatal(err)
	}
	next, err := s.Desk(ctx, second, false, "", 0)
	if err != nil || next.Offer == nil || next.Offer.TicketID != current.Offer.TicketID || !next.Offer.QueuedAt.Equal(current.Offer.QueuedAt) {
		t.Fatal(next, err)
	}
	previous, err := s.Desk(ctx, first, false, "", 0)
	if err != nil || previous.Offer != nil || previous.Presence.SkipsUsed != 1 {
		t.Fatal(previous, err)
	}
}
