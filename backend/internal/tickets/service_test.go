package tickets

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type fakeRepo struct {
	company   uuid.UUID
	line      string
	called    int
	ticket    Ticket
	active    bool
	events    []IntegrationEvent
	history   []StatusChange
	assigned  bool
	role      string
	closed    bool
	escalated bool
	rated     bool
}

func (r *fakeRepo) LockOperator(_ context.Context, companyID, operatorID uuid.UUID) (Operator, error) {
	role := r.role
	if role == "" {
		role = "operator_l1"
	}
	return Operator{ID: operatorID, CompanyID: &companyID, Role: role}, nil
}
func (r *fakeRepo) HasActive(context.Context, uuid.UUID, uuid.UUID) (bool, error) {
	return r.active, nil
}
func (r *fakeRepo) LockTicket(context.Context, uuid.UUID, uuid.UUID) (Ticket, error) {
	return r.ticket, nil
}
func (r *fakeRepo) SaveAssignment(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, time.Time) error {
	r.assigned = true
	return nil
}
func (r *fakeRepo) AddStatusChange(_ context.Context, change StatusChange) error {
	r.history = append(r.history, change)
	return nil
}
func (r *fakeRepo) Emit(_ context.Context, event IntegrationEvent) error {
	r.events = append(r.events, event)
	return nil
}
func (r *fakeRepo) SaveEscalation(context.Context, Ticket, uuid.UUID, *string, time.Time) error {
	r.escalated = true
	return nil
}
func (r *fakeRepo) SaveClosure(context.Context, Ticket, uuid.UUID, time.Time) error {
	r.closed = true
	return nil
}
func (r *fakeRepo) HasRating(context.Context, uuid.UUID) (bool, error) { return r.rated, nil }

func (r *fakeRepo) WithinCompany(_ context.Context, id uuid.UUID, fn func(Repository) error) error {
	r.company = id
	r.called++
	return fn(r)
}
func (r *fakeRepo) ListQueue(_ context.Context, _ uuid.UUID, line string) ([]Ticket, error) {
	r.line = line
	return []Ticket{r.ticket}, nil
}
func (r *fakeRepo) ActiveForOperator(context.Context, uuid.UUID, uuid.UUID) (*Ticket, error) {
	return nil, nil
}
func (r *fakeRepo) ByID(context.Context, uuid.UUID, uuid.UUID) (Ticket, error) { return r.ticket, nil }

func TestQueueRestrictsRoleAndScopesTenant(t *testing.T) {
	companyID := uuid.New()
	repo := &fakeRepo{ticket: Ticket{EscalationLevel: "l1"}}
	service, _ := NewService(repo, nil)
	p := auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	items, err := service.ListQueue(context.Background(), p, "l1")
	if err != nil || len(items) != 1 || repo.company != companyID || repo.line != "l1" || repo.called != 1 {
		t.Fatalf("queue result=%v err=%v repo=%+v", items, err, repo)
	}
	if _, err := service.ListQueue(context.Background(), p, "l2"); !errors.Is(err, ErrAccessDenied) || repo.called != 1 {
		t.Fatalf("L1 operator accessed L2: %v", err)
	}
	p.User.CompanyID = nil
	if _, err := service.ListQueue(context.Background(), p, "l1"); !errors.Is(err, ErrAccessDenied) || repo.called != 1 {
		t.Fatalf("unassigned operator accessed queue: %v", err)
	}
}

func TestTicketReadRejectsOtherLine(t *testing.T) {
	companyID := uuid.New()
	repo := &fakeRepo{ticket: Ticket{EscalationLevel: "l2"}}
	service, _ := NewService(repo, nil)
	p := auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	if _, err := service.Get(context.Background(), p, uuid.New()); !errors.Is(err, ErrAccessDenied) {
		t.Fatalf("L1 operator accessed L2 ticket: %v", err)
	}
}

func TestAssignWritesHistoryAndRecipientSpecificEvents(t *testing.T) {
	companyID, ticketID, operatorID := uuid.New(), uuid.New(), uuid.New()
	repo := &fakeRepo{ticket: Ticket{ID: ticketID, CompanyID: companyID, TicketNumber: 42, Status: "new", EscalationLevel: "l1", Client: Client{TelegramChatID: 123}}}
	service, _ := NewService(repo, nil)
	now := time.Date(2026, 12, 2, 12, 0, 0, 0, time.UTC)
	service.now = func() time.Time { return now }
	p := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	correlationID := uuid.New()
	ctx := requestctx.WithRequestID(context.Background(), correlationID.String(), true)
	result, err := service.Assign(ctx, p, ticketID)
	if err != nil {
		t.Fatal(err)
	}
	if !repo.assigned || len(repo.history) != 1 || repo.history[0].Trigger != "operator_take" || result.Status != "in_progress" || len(repo.events) != 3 {
		t.Fatalf("assignment=%+v history=%+v events=%+v", result, repo.history, repo.events)
	}
	want := []string{"analytics.ticket.status_changed", "analytics.ticket.assigned", "bot." + companyID.String() + ".ticket.taken"}
	for i, event := range repo.events {
		if event.RoutingKey != want[i] || event.CorrelationID != correlationID || event.TicketID != ticketID {
			t.Fatalf("event %d: %+v", i, event)
		}
		var payload map[string]any
		if err := json.Unmarshal(event.Payload, &payload); err != nil || payload["ticket_id"] != ticketID.String() {
			t.Fatalf("event %d payload=%s err=%v", i, event.Payload, err)
		}
	}
	repo.active = true
	repo.assigned = false
	if _, err := service.Assign(ctx, p, uuid.New()); !errors.Is(err, ErrActiveExists) || repo.assigned {
		t.Fatalf("busy operator: error=%v assigned=%t", err, repo.assigned)
	}
}

func TestEscalateUpdatesLevelAndEvents(t *testing.T) {
	companyID, ticketID, operatorID := uuid.New(), uuid.New(), uuid.New()
	repo := &fakeRepo{ticket: Ticket{ID: ticketID, CompanyID: companyID, TicketNumber: 42, Status: "waiting_client", EscalationLevel: "l1", AssignedOperatorID: &operatorID, Client: Client{TelegramChatID: 123}}}
	service, _ := NewService(repo, nil)
	p := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	reason := "  Need L2  "
	result, err := service.Escalate(context.Background(), p, ticketID, &reason)
	if err != nil {
		t.Fatal(err)
	}
	if !repo.escalated || result.Status != "in_progress" || result.EscalationLevel != "l2" || result.AssignedOperatorID != nil || len(repo.history) != 1 || repo.history[0].Trigger != "operator_escalate" || len(repo.events) != 3 {
		t.Fatalf("result=%+v history=%+v events=%+v", result, repo.history, repo.events)
	}
	if result.EscalationReason == nil || *result.EscalationReason != "Need L2" || repo.events[1].RoutingKey != "analytics.ticket.escalated" || repo.events[2].RoutingKey != "bot."+companyID.String()+".ticket.escalated" {
		t.Fatalf("reason=%v events=%+v", result.EscalationReason, repo.events)
	}
	repo.escalated = false
	repo.ticket.AssignedOperatorID = nil
	if _, err := service.Escalate(context.Background(), p, ticketID, nil); !errors.Is(err, ErrAccessDenied) || repo.escalated {
		t.Fatalf("unowned ticket escalation: %v", err)
	}
	tooLong := strings.Repeat("a", 1001)
	if _, err := service.Escalate(context.Background(), p, ticketID, &tooLong); !errors.Is(err, ErrValidation) {
		t.Fatalf("long reason: %v", err)
	}
}

func TestCloseRecordsNotesAndRatingDecision(t *testing.T) {
	companyID, ticketID, operatorID := uuid.New(), uuid.New(), uuid.New()
	repo := &fakeRepo{role: "operator_l2", rated: true, ticket: Ticket{ID: ticketID, CompanyID: companyID, TicketNumber: 42, Status: "in_progress", EscalationLevel: "l2", AssignedOperatorID: &operatorID, Client: Client{TelegramChatID: 123}}}
	service, _ := NewService(repo, nil)
	p := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL2}}
	notes := "  Resolved  "
	result, err := service.Close(context.Background(), p, ticketID, &notes)
	if err != nil {
		t.Fatal(err)
	}
	if !repo.closed || result.Status != "closed" || result.AssignedOperatorID != nil || len(repo.history) != 1 || repo.history[0].Comment == nil || *repo.history[0].Comment != "Resolved" || len(repo.events) != 2 {
		t.Fatalf("result=%+v history=%+v events=%+v", result, repo.history, repo.events)
	}
	var payload map[string]any
	if err := json.Unmarshal(repo.events[1].Payload, &payload); err != nil || payload["request_rating"] != false {
		t.Fatalf("rated closure payload=%s err=%v", repo.events[1].Payload, err)
	}
	repo.rated = false
	repo.events = nil
	if _, err := service.Close(context.Background(), p, ticketID, nil); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(repo.events[1].Payload, &payload); err != nil || payload["request_rating"] != true {
		t.Fatalf("unrated closure payload=%s err=%v", repo.events[1].Payload, err)
	}
	repo.closed = false
	repo.ticket.Status = "closed"
	if _, err := service.Close(context.Background(), p, ticketID, nil); !errors.Is(err, ErrAccessDenied) || repo.closed {
		t.Fatalf("closed ticket: %v", err)
	}
}
