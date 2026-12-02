package tickets

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type fakeRepo struct {
	company  uuid.UUID
	line     string
	called   int
	ticket   Ticket
	active   bool
	events   []IntegrationEvent
	history  []StatusChange
	assigned bool
}

func (r *fakeRepo) LockOperator(_ context.Context, companyID, operatorID uuid.UUID) (Operator, error) {
	return Operator{ID: operatorID, CompanyID: &companyID, Role: "operator_l1"}, nil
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
