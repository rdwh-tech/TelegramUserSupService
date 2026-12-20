//go:build integration

package miniapp

import (
	"context"
	"fmt"
	"github.com/google/uuid"

	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
	"net/url"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"
)

func miniappDB(t *testing.T) *gorm.DB {
	t.Helper()
	base := os.Getenv("TEST_DSN")
	if base == "" {
		t.Fatal("TEST_DSN is required")
	}
	admin, err := gorm.Open(postgres.Open(base), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	if err != nil {
		t.Fatal(err)
	}
	schema := "miniapp_" + strings.ReplaceAll(uuid.NewString(), "-", "")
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

type token string

func (t token) BotToken(context.Context, uuid.UUID) (string, error) { return string(t), nil }
func launch(now time.Time, q string) string {
	v := url.Values{"auth_date": {strconv.FormatInt(now.Unix(), 10)}, "query_id": {q}, "user": {`{"id":123}`}}
	secret := hmac.New(sha256.New, []byte("WebAppData"))
	secret.Write([]byte("bot"))
	mac := hmac.New(sha256.New, secret.Sum(nil))
	fmt.Fprintf(mac, "auth_date=%s\nquery_id=%s\nuser=%s", v.Get("auth_date"), q, v.Get("user"))
	return "hash=" + hex.EncodeToString(mac.Sum(nil)) + "&" + v.Encode()
}
func seed(t *testing.T) (*Service, ClientPrincipal) {
	db := miniappDB(t)
	p := ClientPrincipal{CompanyID: uuid.New(), ClientID: uuid.New()}
	for _, r := range []*gorm.DB{db.Exec("INSERT INTO companies(id,name) VALUES(?,'Test')", p.CompanyID),
		db.Exec("INSERT INTO bot_configs(company_id,bot_token_hash,welcome_message,is_connected) VALUES(?,?, 'Hello',true)", p.CompanyID, fmt.Sprintf("%x", sha256.Sum256([]byte("bot")))),
		db.Exec("INSERT INTO clients(id,company_id,telegram_user_id,telegram_chat_id) VALUES(?,?,123,123)", p.ClientID, p.CompanyID)} {
		if r.Error != nil {
			t.Fatal(r.Error)
		}
	}
	return New(db, token("bot")), p
}
func TestLaunch(t *testing.T) {
	s, p := seed(t)
	ctx := context.Background()
	now := time.Now()
	s.clock = func() time.Time { return now }
	raw := launch(now, "a")
	for _, bad := range []string{raw + "&user=x", raw + "x", launch(now.Add(-301*time.Second), "a"), launch(now.Add(31*time.Second), "a"), "hash=aa"} {
		if _, e := s.Exchange(ctx, p.CompanyID, bad); e != InvalidLaunch {
			t.Fatal(e)
		}
	}
	out, e := s.Exchange(ctx, p.CompanyID, raw)
	if e != nil {
		t.Fatal(e)
	}
	a, b, _ := strings.Cut(raw, "&")
	if _, e = s.Exchange(ctx, p.CompanyID, b+"&"+a); e != Replay {
		t.Fatal(e)
	}
	bearer := "Bearer " + out.AccessToken
	got, e := s.Authenticate(ctx, bearer)
	if e != nil || got.ClientID != p.ClientID {
		t.Fatal(e)
	}
	for _, bad := range []string{"Bearer staff", bearer + "x", strings.Replace(bearer, p.CompanyID.String(), uuid.NewString(), 1)} {
		if _, e = s.Authenticate(ctx, bad); e != Unauthorized {
			t.Fatal(e)
		}
	}
	now = now.Add(time.Hour)
	if _, e = s.Authenticate(ctx, bearer); e != Unauthorized {
		t.Fatal(e)
	}
	if e = s.Cleanup(ctx); e != nil {
		t.Fatal(e)
	}
	out, e = s.Exchange(ctx, p.CompanyID, launch(now, "new"))
	bearer = "Bearer " + out.AccessToken
	if e != nil {
		t.Fatal(e)
	}
	s.db.Exec("UPDATE bot_configs SET bot_token_hash=repeat('a',64)")
	if _, e = s.Authenticate(ctx, bearer); e != Unauthorized {
		t.Fatal(e)
	}
}
func opened(t *testing.T) (*Service, ClientPrincipal, Ticket) {
	t.Helper()
	s, p := seed(t)
	ctx := context.Background()
	for _, q := range []string{"INSERT INTO company_sla_policies(company_id) VALUES(?)", "INSERT INTO company_schedule_versions(company_id,version,schedule) VALUES(?,1,'[{},{},{},{},{},{},{}]')"} {
		if e := s.db.Exec(q, p.CompanyID).Error; e != nil {
			t.Fatal(e)
		}
	}
	c := Command{Key: uuid.New()}
	var ticket Ticket
	for i := 0; i < 2; i++ {
		raw, e := s.Open(ctx, p, c, false)
		if e != nil {
			t.Fatal(e)
		}
		if e = json.Unmarshal(raw, &ticket); e != nil || ticket.Cycle != 1 {
			t.Fatal(e)
		}
	}
	return s, p, ticket
}
func TestLifecycle(t *testing.T) {
	s, p, ticket := opened(t)
	ctx := context.Background()
	if _, e := s.Open(ctx, p, Command{Key: uuid.New()}, false); e != Active {
		t.Fatal(e)
	}
	if _, e := s.Ticket(ctx, ClientPrincipal{CompanyID: p.CompanyID, ClientID: uuid.New()}, ticket.ID); e != NotFound {
		t.Fatal(e)
	}
	home, e := s.Home(ctx, p)
	if e != nil || home.Active == nil || home.Welcome.Text != "Hello" {
		t.Fatal(home, e)
	}
	if _, e := s.FAQ(ctx, p); e != nil {
		t.Fatal(e)
	}
	if _, e := s.Feed(ctx, p, 30, ""); e != nil {
		t.Fatal(e)
	}
	if e = s.db.Exec("UPDATE tickets SET status='closed',closed_at=now() WHERE id=?", ticket.ID).Error; e != nil {
		t.Fatal(e)
	}
	home, e = s.Home(ctx, p)
	if e != nil || home.Pending == nil || !home.LastClosed.CanReopen {
		t.Fatal(home, e)
	}
	c := Command{uuid.New(), ticket.ID, 1}
	if _, e = s.Rate(ctx, p, c, 5); e != nil {
		t.Fatal(e)
	}
	if _, e = s.Rate(ctx, p, c, 4); e != Mismatch {
		t.Fatal(e)
	}
	next := Command{uuid.New(), ticket.ID, 1}
	if _, e = s.Rate(ctx, p, next, 5); e != AlreadyRated {
		t.Fatal(e)
	}
	if _, e = s.Open(ctx, p, next, true); e != nil {
		t.Fatal(e)
	}
	if _, e = s.Rate(ctx, p, c, 5); e != nil {
		t.Fatal(e)
	}
	if _, e = s.Rate(ctx, p, next, 5); e != Stale {
		t.Fatal(e)
	}
}
