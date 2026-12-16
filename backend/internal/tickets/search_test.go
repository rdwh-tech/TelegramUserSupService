package tickets

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

func TestSearchRequiresAdminAndValidatesFilters(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	repo := &fakeRepo{ticket: Ticket{ID: ticketID, CompanyID: companyID}}
	service, _ := NewService(repo, nil)
	admin := auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleAdmin}}
	operator := admin
	operator.User.Role = auth.RoleOperatorL1
	if _, err := service.Search(context.Background(), operator, SearchFilter{}); !errors.Is(err, ErrAccessDenied) {
		t.Fatalf("operator search error=%v", err)
	}
	if repo.called != 0 {
		t.Fatal("unauthorized search queried repository")
	}
	for _, filter := range []SearchFilter{{Status: "invalid"}, {Limit: 101}, {Offset: -1}, {CreatedFrom: timePtr(time.Now().Add(time.Hour)), CreatedTo: timePtr(time.Now())}} {
		if _, err := service.Search(context.Background(), admin, filter); !errors.Is(err, ErrValidation) {
			t.Fatalf("filter=%+v error=%v", filter, err)
		}
	}
	items, err := service.Archive(context.Background(), admin, SearchFilter{TicketID: &ticketID})
	if err != nil || len(items) != 1 || repo.filter.Status != "closed" || repo.filter.Limit != 100 || repo.company != companyID {
		t.Fatalf("archive=%+v filter=%+v error=%v", items, repo.filter, err)
	}
}

func TestHistoryRespectsTicketLine(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	repo := &fakeRepo{ticket: Ticket{ID: ticketID, CompanyID: companyID, EscalationLevel: "l2"}, history: []StatusChange{{TicketID: ticketID, NewStatus: "in_progress"}}}
	service, _ := NewService(repo, nil)
	l1 := auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	if _, err := service.History(context.Background(), l1, ticketID); !errors.Is(err, ErrAccessDenied) {
		t.Fatalf("L1 history error=%v", err)
	}
	l2 := l1
	l2.User.Role = auth.RoleOperatorL2
	changes, err := service.History(context.Background(), l2, ticketID)
	if err != nil || len(changes) != 1 {
		t.Fatalf("L2 history=%+v error=%v", changes, err)
	}
}

func timePtr(value time.Time) *time.Time { return &value }

func TestArchiveRestrictsOperatorsBeforePagination(t *testing.T) {
	companyID, other := uuid.New(), uuid.New()
	repo := &fakeRepo{}
	service, _ := NewService(repo, nil)
	p := auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	filter := SearchFilter{OperatorID: &other, Status: "new", Limit: 5}
	if _, err := service.Archive(context.Background(), p, filter); err != nil ||
		repo.filter.archiveLine != "l1" || repo.filter.closedBy == nil || *repo.filter.closedBy != p.User.ID ||
		repo.filter.Status != "closed" || repo.company != companyID {
		t.Fatalf("L1 scope=%+v error=%v", repo.filter, err)
	}
	p.User.Role = auth.RoleOperatorL2
	if _, err := service.Archive(context.Background(), p, filter); err != nil ||
		repo.filter.archiveLine != "l2" || repo.filter.closedBy != nil || repo.filter.Status != "closed" {
		t.Fatalf("L2 scope=%+v error=%v", repo.filter, err)
	}
	p.User.IsBlocked = true
	if _, err := service.Archive(context.Background(), p, filter); !errors.Is(err, ErrAccessDenied) {
		t.Fatalf("blocked operator error=%v", err)
	}
}
