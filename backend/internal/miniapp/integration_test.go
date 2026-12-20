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
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/storage"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
	"io"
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

var TestFixtureForHTTP = opened
var SignedLaunch = launch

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
func TestDirect(t *testing.T) {
	s, p, ticket := opened(t)
	ctx := context.Background()
	root := t.TempDir()
	store, e := storage.NewLocal(root)
	if e != nil {
		t.Fatal(e)
	}
	s.SetStorage(store)
	c := Command{uuid.New(), ticket.ID, 1}
	files := []messages.Upload{{FileName: "file.txt", Data: []byte("hello")}}
	var msg Message
	for i := 0; i < 2; i++ {
		raw, e := s.Send(ctx, p, c, "**plain**", files)
		if e != nil {
			t.Fatal(e)
		}
		if e = json.Unmarshal(raw, &msg); e != nil || msg.Seq != 1 || len(msg.Attachments) != 1 || msg.Text != "**plain**" || string(msg.Entities) != "[]" {
			t.Fatal(string(raw), e)
		}
	}
	id := msg.Attachments[0].ID
	_, file, e := s.Download(ctx, p, id)
	if e != nil {
		t.Fatal(e)
	}
	data, e := io.ReadAll(file)
	file.Close()
	if e != nil || string(data) != "hello" {
		t.Fatal(e)
	}
	other := p
	other.ClientID = uuid.New()
	if _, _, e = s.Download(ctx, other, id); e != NotFound {
		t.Fatal(e)
	}
	if _, e = s.Send(ctx, other, c, "hello", files); e != NotFound {
		t.Fatal(e)
	}
	files[0].Data = []byte("changed")
	if _, e = s.Send(ctx, p, c, "**plain**", files); e != Mismatch {
		t.Fatal(e)
	}
	entries, e := os.ReadDir(root)
	if e != nil || len(entries) != 1 {
		t.Fatal(e, entries)
	}
	for _, name := range []string{"../bad.txt", "bad.pdf", "bad.zip", "bad.docx"} {
		files[0].FileName = name
		if _, e = s.Send(ctx, p, c, "", files); e != Invalid {
			t.Fatal(name, e)
		}
	}
	var count int64
	if e = s.db.Raw("SELECT count(*) FROM ticket_messages m JOIN message_attachments a ON a.message_id=m.id WHERE m.telegram_message_id IS NULL AND a.telegram_file_id IS NULL").Scan(&count).Error; e != nil || count != 1 {
		t.Fatal(e, count)
	}
}
func TestHistory(t *testing.T) {
	s, p, ticket := opened(t)
	ctx := context.Background()
	id := ticket.ID
	same := Command{uuid.New(), id, 1}
	done := make(chan error, 8)
	for i := 0; i < 8; i++ {
		c := same
		if i >= 4 {
			c.Key = uuid.New()
		}
		go func() { _, e := s.Send(ctx, p, c, "test", nil); done <- e }()
	}
	for i := 0; i < 8; i++ {
		if e := <-done; e != nil {
			t.Fatal(e)
		}
	}
	var events int64
	if e := s.db.Raw("SELECT count(*) FROM outbox_events WHERE routing_key='analytics.message.created'").Scan(&events).Error; e != nil || events != 5 {
		t.Fatal(e, events)
	}
	if e := s.db.Exec(`INSERT INTO ticket_messages(ticket_id,sender_type,content,entities) VALUES(?,'operator','hi','[{"type":"bold","offset":0,"length":2}]')`, id).Error; e != nil {
		t.Fatal(e)
	}
	for _, tc := range []struct {
		b, a, first  int64
		n            int
		older, newer bool
	}{{0, -1, 5, 2, true, false}, {0, 0, 1, 2, false, true}, {5, -1, 3, 2, true, true}, {0, 4, 5, 2, true, false}, {0, 6, 0, 0, true, false}, {1, -1, 0, 0, false, true}} {
		h, e := s.History(ctx, p, id, tc.b, tc.a, 2)
		if e != nil || h.Ticket.ID != id || len(h.Items) != tc.n || h.Older != tc.older || h.Newer != tc.newer {
			t.Fatal(tc, h, e)
		}
		for i, m := range h.Items {
			if m.Seq != tc.first+int64(i) || m.Seq == 6 && !strings.Contains(string(m.Entities), "bold") {
				t.Fatal(m)
			}
		}
	}
}
func TestAudience(t *testing.T) {
	s, p := seed(t)
	ctx := context.Background()
	user := uuid.New()
	insert := func(q string, args ...any) {
		t.Helper()
		if e := s.db.Exec(q, args...).Error; e != nil {
			t.Fatal(e)
		}
	}
	insert("INSERT INTO users(id,company_id,role,login,password_hash,full_name) VALUES(?,?,'operator_l1','one','x','test')", user, p.CompanyID)
	for i := 0; i < 3; i++ {
		id := uuid.New()
		insert("INSERT INTO broadcast_campaigns(id,company_id,created_by_user_id,message_text,status,completed_at) VALUES(?,?,?,'news','completed','2026-01-01')", id, p.CompanyID, user)
		if i != 0 {
			insert("INSERT INTO broadcast_recipients(campaign_id,company_id,client_id,telegram_chat_id) VALUES(?,?,?,123)", id, p.CompanyID, p.ClientID)
		}
	}
	first, e := s.Feed(ctx, p, 1, "")
	if e != nil || len(first.Items) != 1 || first.Next == nil {
		t.Fatal(first, e)
	}
	second, e := s.Feed(ctx, p, 1, *first.Next)
	if e != nil || len(second.Items) != 1 || second.Next != nil || second.Items[0].ID == first.Items[0].ID {
		t.Fatal(second, e)
	}
	insert("INSERT INTO company_faqs(company_id,question,answer,is_active) VALUES(?,'x','hide',false),(?,'y','show',true)", p.CompanyID, p.CompanyID)
	rows, e := s.FAQ(ctx, p)
	if e != nil || len(rows) != 1 || rows[0].Answer.Text != "show" {
		t.Fatal(rows, e)
	}
}
func TestConcurrentChannels(t *testing.T) {
	s, p, ticket := opened(t)
	ctx := context.Background()
	id, op := ticket.ID, uuid.New()
	if e := s.db.Exec("INSERT INTO users(id,company_id,role,login,password_hash,full_name) VALUES(?,?,'operator_l1','op','x','test')", op, p.CompanyID).Error; e != nil {
		t.Fatal(e)
	}
	if e := s.db.Exec("UPDATE tickets SET assigned_operator_id=?,status='waiting_client' WHERE id=?", op, id).Error; e != nil {
		t.Fatal(e)
	}
	repo, e := messages.NewPostgresRepository(s.db, nil)
	if e != nil {
		t.Fatal(e)
	}
	svc, e := messages.NewService(repo, nil)
	if e != nil {
		t.Fatal(e)
	}
	staff := auth.Principal{User: auth.User{ID: op, CompanyID: &p.CompanyID, Role: auth.RoleOperatorL1}}
	done := make(chan error, 3)
	go func() {
		answer := "**reply**"
		_, err := svc.SendOperatorWithFiles(ctx, staff, id, &answer, nil, "md1")
		done <- err
	}()
	go func() {
		text := "telegram"
		_, err := svc.CreateClient(ctx, p.CompanyID, id, messages.ClientInput{Type: "text", Content: &text, TelegramMessageID: 77})
		done <- err
	}()
	go func() { _, err := s.Send(ctx, p, Command{uuid.New(), id, 1}, "direct", nil); done <- err }()
	for i := 0; i < 3; i++ {
		if e = <-done; e != nil {
			t.Fatal(e)
		}
	}
	page, e := s.History(ctx, p, id, 0, 0, 30)
	if e != nil || len(page.Items) != 3 || page.Ticket.Status != "in_progress" {
		t.Fatal(e, page)
	}
	for i, m := range page.Items {
		if m.Seq != int64(i+1) || m.Sender == "operator" && (m.Text != "reply" || !strings.Contains(string(m.Entities), "bold")) {
			t.Fatal(m)
		}
	}
	if e = s.db.Exec("UPDATE tickets SET status='closed',closed_at=now() WHERE id=?", id).Error; e != nil {
		t.Fatal(e)
	}
	page, e = s.History(ctx, p, id, 0, 3, 30)
	if e != nil || len(page.Items) != 0 || page.Ticket.Status != "closed" {
		t.Fatal(e, page)
	}
	if _, e = s.Send(ctx, p, Command{uuid.New(), id, 1}, "closed", nil); e != Closed {
		t.Fatal(e)
	}
	if _, e = s.Open(ctx, p, Command{uuid.New(), id, 1}, true); e != nil {
		t.Fatal(e)
	}
	raw, e := s.Send(ctx, p, Command{uuid.New(), id, 2}, "again", nil)
	if e != nil || !strings.Contains(string(raw), `"seq":4`) {
		t.Fatal(e, string(raw))
	}
}
func TestLaunchBindings(t *testing.T) {
	s, p := seed(t)
	ctx := context.Background()
	raw := launch(time.Now(), "binding")
	run := func(q string, args ...any) {
		t.Helper()
		if e := s.db.Exec(q, args...).Error; e != nil {
			t.Fatal(e)
		}
	}
	if _, e := s.Exchange(ctx, uuid.New(), raw); e != Unavailable {
		t.Fatal(e)
	}
	if _, e := s.Exchange(ctx, p.CompanyID, ""); e != Invalid {
		t.Fatal(e)
	}
	run("UPDATE clients SET telegram_user_id=456")
	if _, e := s.Exchange(ctx, p.CompanyID, raw); e != StartRequired {
		t.Fatal(e)
	}
	run("UPDATE clients SET telegram_user_id=123")
	session, e := s.Exchange(ctx, p.CompanyID, raw)
	if e != nil {
		t.Fatal(e)
	}
	bearer := "Bearer " + session.AccessToken
	run("UPDATE bot_configs SET is_connected=false")
	if _, e = s.Authenticate(ctx, bearer); e != Unauthorized {
		t.Fatal(e)
	}
	if _, e = s.Exchange(ctx, p.CompanyID, raw); e != Unavailable {
		t.Fatal(e)
	}
	run("UPDATE bot_configs SET is_connected=true")
	run("UPDATE miniapp_sessions SET revoked_at=now()")
	if _, e = s.Authenticate(ctx, bearer); e != Unauthorized {
		t.Fatal(e)
	}
	other := uuid.New()
	run("INSERT INTO companies(id,name) VALUES(?,'other')", other)
	run("INSERT INTO bot_configs(company_id,bot_token_hash,welcome_message,is_connected) SELECT ?,bot_token_hash,'Hello',true FROM bot_configs", other)
	if _, e = s.Exchange(ctx, p.CompanyID, launch(time.Now(), "ambiguous")); e != Unavailable {
		t.Fatal(e)
	}
}
func TestOrphans(t *testing.T) {
	s, p, ticket := opened(t)
	ctx := context.Background()
	dir := t.TempDir()
	store, e := storage.NewLocal(dir)
	if e != nil {
		t.Fatal(e)
	}
	s.SetStorage(store)
	if _, e = s.Send(ctx, p, Command{uuid.New(), ticket.ID, 1}, "", []messages.Upload{{FileName: "file.txt", Data: []byte("hello")}}); e != nil {
		t.Fatal(e)
	}
	if e = store.Stage(ctx, uuid.New(), []byte("interrupted")); e != nil {
		t.Fatal(e)
	}
	s.clock = func() time.Time { return time.Now().Add(48 * time.Hour) }
	if e = s.Cleanup(ctx); e != nil {
		t.Fatal(e)
	}
	files, e := os.ReadDir(dir)
	if e != nil || len(files) != 1 {
		t.Fatal(e, files)
	}
}
func TestInvalidSignedFields(t *testing.T) {
	now := time.Now()
	for _, input := range []string{"%zz", launch(now, "ok") + "&chat_type=group", "hash=xx"} {
		if _, _, e := verify(input, "bot", now); e != InvalidLaunch {
			t.Fatal(e)
		}
	}
	for _, extra := range []string{"chat_type=group", "chat=group", "user=bad", "user={\"id\":0}", "user={\"id\":1,\"is_bot\":true}"} {
		k, v, _ := strings.Cut(extra, "=")
		fields := url.Values{"auth_date": {strconv.FormatInt(now.Unix(), 10)}, "user": {`{"id":123}`}}
		fields.Set(k, v)
		check, _ := url.QueryUnescape(strings.ReplaceAll(fields.Encode(), "&", "\n"))
		secret := hmac.New(sha256.New, []byte("WebAppData"))
		secret.Write([]byte("bot"))
		mac := hmac.New(sha256.New, secret.Sum(nil))
		mac.Write([]byte(check))
		fields.Set("hash", hex.EncodeToString(mac.Sum(nil)))
		if _, _, e := verify(fields.Encode(), "bot", now); e != InvalidLaunch {
			t.Fatal(extra, e)
		}
	}
}
