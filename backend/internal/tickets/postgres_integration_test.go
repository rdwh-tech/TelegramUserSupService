//go:build integration

package tickets

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"github.com/rdwh-tech/TelegramUserSupService/internal/staff"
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
	db := ticketDB(t)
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
	// An SLA warning takes priority over an older ticket with no analytics row.
	laterClientID, laterTicketID := uuid.New(), uuid.New()
	for _, statement := range []struct {
		sql  string
		args []any
	}{
		{`INSERT INTO clients(id, company_id, telegram_user_id, telegram_chat_id) VALUES (?, ?, 7, 8)`, []any{laterClientID, companyID}},
		{`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id, status, escalation_level) VALUES (?, ?, ?, ?, ?, 'new', 'l1')`, []any{laterTicketID, companyID, laterClientID, policyID, scheduleID}},
		{`INSERT INTO ticket_sla_metrics(ticket_id, frt_deadline, ttr_deadline, sla_status) VALUES (?, now() + interval '1 hour', now() + interval '2 hours', 'warning')`, []any{laterTicketID}},
	} {
		if err := db.Exec(statement.sql, statement.args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	if err := repo.WithinCompany(context.Background(), companyID, func(tx Repository) error {
		rows, e := tx.ListQueue(context.Background(), companyID, "l1")
		if e != nil {
			return e
		}
		if len(rows) != 2 || rows[0].ID != laterTicketID || rows[0].SLAStatus == nil || *rows[0].SLAStatus != "warning" || rows[1].ID != ticketID || rows[1].SLAStatus != nil {
			t.Fatalf("SLA priority queue: %+v", rows)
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
	if err := repo.WithinCompany(context.Background(), companyID, func(tx Repository) error {
		found, e := tx.Search(context.Background(), companyID, SearchFilter{Status: "in_progress", TicketID: &ticketID, Limit: 10})
		if e != nil {
			return e
		}
		if len(found) != 1 || found[0].ID != ticketID {
			t.Fatalf("ticket search=%+v", found)
		}
		changes, e := tx.StatusHistory(context.Background(), companyID, ticketID)
		if e != nil {
			return e
		}
		if len(changes) == 0 || changes[len(changes)-1].Trigger != "operator_take" {
			t.Fatalf("history=%+v", changes)
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := repo.WithinCompany(context.Background(), otherID, func(tx Repository) error {
		found, e := tx.Search(context.Background(), otherID, SearchFilter{TicketID: &ticketID, Limit: 10})
		if e != nil {
			return e
		}
		if len(found) != 0 {
			t.Fatalf("cross-tenant search=%+v", found)
		}
		changes, e := tx.StatusHistory(context.Background(), otherID, ticketID)
		if e != nil {
			return e
		}
		if len(changes) != 0 {
			t.Fatalf("cross-tenant history=%+v", changes)
		}
		return nil
	}); err != nil {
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
	waited, err := service.WaitForClient(context.Background(), principal, ticketID)
	if err != nil || waited.Status != "waiting_client" {
		t.Fatalf("wait result=%+v error=%v", waited, err)
	}
	if _, err := service.WaitForClient(context.Background(), principal, ticketID); err != ErrTransitionForbidden {
		t.Fatalf("repeat wait error=%v", err)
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
	if afterEscalation != 8 {
		t.Fatalf("outbox after escalation=%d, want 8", afterEscalation)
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
	rated, err := service.Get(context.Background(), l2Principal, ticketID)
	if err != nil || rated.RatingScore == nil || *rated.RatingScore != 5 {
		t.Fatalf("expected closed ticket rating 5, got %v, err=%v", rated.RatingScore, err)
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
	serviceToken := strings.Repeat("s", 40)
	tokenHash := sha256.Sum256([]byte(serviceToken))
	if err := db.Exec(`INSERT INTO bot_service_tokens(company_id, token_hash) VALUES (?, ?)`, companyID, hex.EncodeToString(tokenHash[:])).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.AuthenticateBot(context.Background(), "invalid"); err != ErrInvalidServiceToken {
		t.Fatalf("invalid bot token: %v", err)
	}
	if id, err := service.AuthenticateBot(context.Background(), serviceToken); err != nil || id != companyID {
		t.Fatalf("bot authentication: company=%s error=%v", id, err)
	}
	if err := db.Exec(`UPDATE bot_service_tokens SET revoked_at = now() WHERE company_id = ?`, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.AuthenticateBot(context.Background(), serviceToken); err != ErrInvalidServiceToken {
		t.Fatalf("revoked bot token: %v", err)
	}
	if err := db.Exec(`UPDATE bot_service_tokens SET revoked_at = NULL WHERE company_id = ?`, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`UPDATE companies SET is_active = false WHERE id = ?`, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.AuthenticateBot(context.Background(), serviceToken); err != ErrCompanyInactive {
		t.Fatalf("inactive company bot authentication: %v", err)
	}
	if err := db.Exec(`UPDATE companies SET is_active = true WHERE id = ?`, companyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`UPDATE company_schedule_versions SET schedule = (
		SELECT jsonb_agg(jsonb_build_object('day_of_week', d, 'is_working_day', d < 6,
		'start_time', '09:00', 'end_time', '18:00', 'timezone', 'Europe/Moscow') ORDER BY d)
		FROM generate_series(1, 7) AS d) WHERE id = ?`, scheduleID).Error; err != nil {
		t.Fatal(err)
	}
	key := uuid.New()
	name := "Client"
	create := CreateInput{ClientInput: ClientInput{TelegramUserID: 99, TelegramChatID: 100, FullName: &name}, IdempotencyKey: key}
	created, err := service.CreateBotTicket(context.Background(), companyID, create)
	if err != nil || created.Status != "new" || created.TicketNumber == 0 {
		t.Fatalf("created bot ticket=%+v err=%v", created, err)
	}
	var createdPayload []byte
	if err := db.Raw(`SELECT payload FROM outbox_events WHERE aggregate_id = ? AND event_type = 'ticket.created'`, created.TicketID).Row().Scan(&createdPayload); err != nil {
		t.Fatal(err)
	}
	var payload struct {
		Schedule struct {
			Days []map[string]any `json:"days"`
		} `json:"schedule"`
		SLAPolicy struct {
			L1 struct {
				FRT int `json:"frt_limit_minutes"`
			} `json:"l1"`
		} `json:"sla_policy"`
	}
	if err := json.Unmarshal(createdPayload, &payload); err != nil || len(payload.Schedule.Days) != 7 || payload.SLAPolicy.L1.FRT <= 0 {
		t.Fatalf("created event snapshot=%s err=%v", createdPayload, err)
	}
	replayed, err := service.CreateBotTicket(context.Background(), companyID, create)
	if err != nil || replayed.TicketID != created.TicketID || replayed.TicketNumber != created.TicketNumber {
		t.Fatalf("replayed bot ticket=%+v err=%v", replayed, err)
	}
	create.IdempotencyKey = uuid.New()
	if _, err := service.CreateBotTicket(context.Background(), companyID, create); !errors.Is(err, ErrClientActive) {
		t.Fatalf("duplicate active client ticket: %v", err)
	}
	var botTicketCount int64
	if err := db.Raw(`SELECT count(*) FROM tickets WHERE id = ?`, created.TicketID).Scan(&botTicketCount).Error; err != nil || botTicketCount != 1 {
		t.Fatalf("bot ticket count=%d err=%v", botTicketCount, err)
	}
	if err := db.Exec(`UPDATE tickets SET status = 'closed', closed_at = now() WHERE id = ?`, created.TicketID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`UPDATE ticket_cycles SET closed_at = now() WHERE ticket_id = ?`, created.TicketID).Error; err != nil {
		t.Fatal(err)
	}
	create.IdempotencyKey = key
	if again, err := service.CreateBotTicket(context.Background(), companyID, create); err != nil || again.TicketID != created.TicketID {
		t.Fatalf("replay after closure=%+v err=%v", again, err)
	}
	reopened, err := service.ReopenBotTicket(context.Background(), companyID, created.TicketID)
	if err != nil || reopened.Status != "new" || reopened.EscalationLevel != "l1" {
		t.Fatalf("reopened bot ticket=%+v err=%v", reopened, err)
	}
	var cycleCount int64
	if err := db.Raw(`SELECT count(*) FROM ticket_cycles WHERE ticket_id = ?`, created.TicketID).Scan(&cycleCount).Error; err != nil || cycleCount != 2 {
		t.Fatalf("reopened ticket cycles=%d err=%v", cycleCount, err)
	}
	if _, err := service.ReopenBotTicket(context.Background(), companyID, created.TicketID); err != ErrReopenNotAllowed {
		t.Fatalf("double reopen: %v", err)
	}
	freshCompanyID, freshPolicyID := uuid.New(), uuid.New()
	if err := db.Exec(`INSERT INTO companies(id, name) VALUES (?, 'Fresh company')`, freshCompanyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO company_sla_policies(id, company_id, version) VALUES (?, ?, 1)`, freshPolicyID, freshCompanyID).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Exec(`INSERT INTO company_schedules(company_id, day_of_week, is_working_day, start_time, end_time, timezone)
		SELECT ?, d, d < 6, '09:00', '18:00', 'Europe/Moscow' FROM generate_series(1, 7) AS d`, freshCompanyID).Error; err != nil {
		t.Fatal(err)
	}
	if _, err := service.CreateBotTicket(context.Background(), freshCompanyID, CreateInput{ClientInput: ClientInput{TelegramUserID: 101, TelegramChatID: 102, FullName: &name}, IdempotencyKey: uuid.New()}); err != nil {
		t.Fatalf("fresh company ticket without preexisting schedule snapshot: %v", err)
	}
	var snapshotCount int64
	if err := db.Raw(`SELECT count(*) FROM company_schedule_versions WHERE company_id = ?`, freshCompanyID).Scan(&snapshotCount).Error; err != nil || snapshotCount != 1 {
		t.Fatalf("fresh company schedule snapshots=%d err=%v", snapshotCount, err)
	}
	unknown, err := service.GetBotClientContext(context.Background(), companyID, 777)
	if err != nil || unknown.ClientID != nil || unknown.ActiveTicket != nil || unknown.PendingRating != nil {
		t.Fatalf("unknown client context=%+v err=%v", unknown, err)
	}
	clientInput := ClientInput{TelegramUserID: 77, TelegramChatID: 700, FullName: &name}
	firstClient, err := service.UpsertBotClient(context.Background(), companyID, clientInput)
	if err != nil || !firstClient.Created || firstClient.TelegramUserID != 77 {
		t.Fatalf("first client upsert=%+v err=%v", firstClient, err)
	}
	clientInput.TelegramChatID = 701
	secondClient, err := service.UpsertBotClient(context.Background(), companyID, clientInput)
	if err != nil || secondClient.Created || secondClient.ClientID != firstClient.ClientID {
		t.Fatalf("second client upsert=%+v err=%v", secondClient, err)
	}
	var chatID int64
	if err := db.Raw(`SELECT telegram_chat_id FROM clients WHERE id = ?`, firstClient.ClientID).Scan(&chatID).Error; err != nil || chatID != 701 {
		t.Fatalf("updated client chat=%d err=%v", chatID, err)
	}
	otherClient, err := service.UpsertBotClient(context.Background(), otherID, clientInput)
	if err != nil || !otherClient.Created || otherClient.ClientID == firstClient.ClientID {
		t.Fatalf("other company client upsert=%+v err=%v", otherClient, err)
	}
	if otherContext, err := service.GetBotClientContext(context.Background(), otherID, 99); err != nil || otherContext.ClientID != nil {
		t.Fatalf("other company saw client: context=%+v err=%v", otherContext, err)
	}
	var activeClientID uuid.UUID
	if err := db.Raw(`SELECT client_id FROM tickets WHERE id = ?`, created.TicketID).Row().Scan(&activeClientID); err != nil {
		t.Fatal(err)
	}
	closedTicketID := uuid.New()
	if err := db.Exec(`INSERT INTO tickets(id, company_id, client_id, sla_policy_id, schedule_version_id,
		status, escalation_level, closed_at) VALUES (?, ?, ?, ?, ?, 'closed', 'l1', now())`,
		closedTicketID, companyID, activeClientID, policyID, scheduleID).Error; err != nil {
		t.Fatal(err)
	}
	clientContext, err := service.GetBotClientContext(context.Background(), companyID, 99)
	if err != nil || clientContext.ClientID == nil || clientContext.ActiveTicket == nil || clientContext.ActiveTicket.TicketID != created.TicketID ||
		clientContext.PendingRating == nil || clientContext.PendingRating.TicketID != closedTicketID {
		t.Fatalf("restored client context=%+v err=%v", clientContext, err)
	}
	if err := db.Exec(`INSERT INTO ticket_ratings(ticket_id, score, rated_at) VALUES (?, 4, now())`, closedTicketID).Error; err != nil {
		t.Fatal(err)
	}
	clientContext, err = service.GetBotClientContext(context.Background(), companyID, 99)
	if err != nil || clientContext.PendingRating != nil || clientContext.ActiveTicket == nil {
		t.Fatalf("rated client context=%+v err=%v", clientContext, err)
	}
}

func ticketDB(t *testing.T) *gorm.DB {
	t.Helper()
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
	return db
}

func TestDispatchAcceptAndRelease(t *testing.T) {
	db := ticketDB(t)
	ctx := context.Background()
	co, policy, schedule := uuid.New(), uuid.New(), uuid.New()
	op := dispatch.Actor{Company: co, ID: uuid.New(), Role: "operator_l1"}
	admin := dispatch.Actor{Company: co, ID: uuid.New(), Role: "admin"}
	exec := func(q string, args ...any) {
		if err := db.Exec(q, args...).Error; err != nil {
			t.Fatal(err)
		}
	}
	exec("INSERT INTO companies(id,name) VALUES(?,'test')", co)
	for _, a := range []dispatch.Actor{op, admin} {
		exec("INSERT INTO users(id,company_id,role,login,password_hash,full_name) VALUES(?,?,?,?,'x','test')", a.ID, co, a.Role, a.Role)
	}
	exec("INSERT INTO company_sla_policies(id,company_id) VALUES(?,?)", policy, co)
	exec("INSERT INTO company_schedule_versions(id,company_id,version,schedule) VALUES(?,?,1,'[]')", schedule, co)
	id, client := uuid.New(), uuid.New()
	exec("INSERT INTO clients(id,company_id,telegram_user_id,telegram_chat_id) VALUES(?,?,1,1)", client, co)
	exec("INSERT INTO tickets(id,company_id,client_id,sla_policy_id,schedule_version_id,status,escalation_level) VALUES(?,?,?,?,?,'new','l1')", id, co, client, policy, schedule)
	exec("INSERT INTO ticket_cycles(ticket_id,cycle_number,sla_policy_id,schedule_version_id,escalation_level,started_at) VALUES(?,1,?,?,'l1',now())", id, policy, schedule)
	repo, _ := NewPostgresRepository(db, nil)
	svc, _ := NewService(repo, nil)
	sr, _ := staff.NewPostgresRepository(db, nil)
	mgmt, _ := staff.NewManagementService(sr, nil)
	s := dispatch.New(db)
	s.Bind(svc.AssignReserved, mgmt.ReleaseAssigned)
	if _, err := s.Settings(ctx, admin, "auto", 1); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Desk(ctx, op, false, "available", 1); err != nil {
		t.Fatal(err)
	}
	p := auth.Principal{User: auth.User{ID: op.ID, CompanyID: &co, Role: auth.RoleOperatorL1}}
	if _, err := svc.Assign(ctx, p, id); err != dispatch.Auto {
		t.Fatal(err)
	}
	if made, err := s.Step(ctx, co); err != nil || !made {
		t.Fatal(made, err)
	}
	d, err := s.Desk(ctx, op, false, "", 0)
	if err != nil || d.Offer == nil {
		t.Fatal(d, err)
	}
	queued, err := svc.Get(ctx, p, id)
	if err != nil || !queued.Reserved || queued.QueuedAt == nil || queued.AssignmentID != nil {
		t.Fatal(queued, err)
	}
	key := uuid.New()
	for i := 0; i < 2; i++ {
		if out, err := s.Decide(ctx, op, key, d.Offer.ID, true); err != nil || out.Outcome != "accepted" {
			t.Fatal(out, err)
		}
	}
	assigned, err := svc.Get(ctx, p, id)
	if err != nil || assigned.AssignmentID == nil || assigned.QueuedAt != nil || assigned.Reserved {
		t.Fatal(assigned, err)
	}
	if _, err = s.Release(ctx, admin, uuid.New(), id, uuid.New(), "test"); err != dispatch.Fault("ASSIGNMENT_CHANGED") {
		t.Fatal(err)
	}
	releaseKey := uuid.New()
	for i := 0; i < 2; i++ {
		if _, err = s.Release(ctx, admin, releaseKey, id, *assigned.AssignmentID, "offline"); err != nil {
			t.Fatal(err)
		}
	}
	for _, q := range []string{"SELECT count(*) FROM audit_logs WHERE action_type='ticket_released'", "SELECT count(*) FROM outbox_events WHERE routing_key='analytics.ticket.assigned'", "SELECT count(*) FROM outbox_events WHERE routing_key='analytics.dispatch.offer_resolved'"} {
		var n int
		if err = db.Raw(q).Scan(&n).Error; err != nil || n != 1 {
			t.Fatal(q, n, err)
		}
	}

	// The next reservation is revoked by a staff change without charging a skip.
	if made, err := s.Step(ctx, co); err != nil || !made {
		t.Fatal(made, err)
	}
	d, err = s.Desk(ctx, op, false, "", 0)
	if err != nil || d.Offer == nil {
		t.Fatal(d, err)
	}
	adminP := auth.Principal{User: auth.User{CompanyID: &co, ID: admin.ID, Role: auth.RoleAdmin}}
	if _, err = mgmt.SetRole(ctx, adminP, op.ID, auth.RoleOperatorL2); err != nil {
		t.Fatal(err)
	}
	if _, err = s.Decide(ctx, op, uuid.New(), d.Offer.ID, true); err != dispatch.Denied {
		t.Fatal(err)
	}
	op.Role = "operator_l2"
	d, err = s.Desk(ctx, op, false, "", 0)
	if err != nil || d.Offer != nil || d.Presence.Availability != "off_shift" || d.Presence.SkipsUsed != 0 {
		t.Fatal(d, err)
	}
	exec("UPDATE tickets SET escalation_level='l2',status='in_progress',escalated_at=now(),updated_at=now() WHERE id=?", id)
	exec("UPDATE ticket_cycles SET escalation_level='l2' WHERE ticket_id=?", id)
	if _, err = s.Desk(ctx, op, false, "available", d.Presence.Version); err != nil {
		t.Fatal(err)
	}
	if made, err := s.Step(ctx, co); err != nil || !made {
		t.Fatal(made, err)
	}
	d, err = s.Desk(ctx, op, false, "", 0)
	if err != nil || d.Offer == nil || d.Offer.Level != "l2" {
		t.Fatal(d, err)
	}
	if _, err = s.Decide(ctx, op, uuid.New(), d.Offer.ID, true); err != nil {
		t.Fatal(err)
	}
	if _, err = s.Release(ctx, admin, uuid.New(), id, *assigned.AssignmentID, "stale"); err != dispatch.Fault("ASSIGNMENT_CHANGED") {
		t.Fatal(err)
	}
	latest, err := svc.Get(ctx, adminP, id)
	if err != nil || latest.AssignmentID == nil {
		t.Fatal(latest, err)
	}
	if _, err = s.Release(ctx, admin, uuid.New(), id, *latest.AssignmentID, "test l2"); err != nil {
		t.Fatal(err)
	}
	latest, err = svc.Get(ctx, adminP, id)
	if err != nil || latest.AssignmentID != nil || latest.QueuedAt == nil || latest.Status != "in_progress" || latest.EscalationLevel != "l2" {
		t.Fatal(latest, err)
	}
}
