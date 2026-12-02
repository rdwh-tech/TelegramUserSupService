package tickets

import (
	"context"
	"errors"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type fakeRepo struct {
	company uuid.UUID
	line    string
	called  int
	ticket  Ticket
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
