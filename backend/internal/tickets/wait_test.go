package tickets

import (
	"context"
	"errors"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

func TestWaitForClientRecordsTransitionAndEvents(t *testing.T) {
	companyID, ticketID, operatorID := uuid.New(), uuid.New(), uuid.New()
	repo := &fakeRepo{ticket: Ticket{ID: ticketID, CompanyID: companyID, TicketNumber: 8, Status: "in_progress", EscalationLevel: "l1",
		AssignedOperatorID: &operatorID, Client: Client{TelegramChatID: 42}}}
	service, _ := NewService(repo, nil)
	p := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	result, err := service.WaitForClient(context.Background(), p, ticketID)
	if err != nil || result.Status != "waiting_client" || !repo.waiting || len(repo.history) != 1 || repo.history[0].Trigger != "operator_wait_client" || len(repo.events) != 2 {
		t.Fatalf("result=%+v history=%+v events=%+v error=%v", result, repo.history, repo.events, err)
	}
	repo.ticket.Status = "waiting_client"
	if _, err := service.WaitForClient(context.Background(), p, ticketID); !errors.Is(err, ErrTransitionForbidden) {
		t.Fatalf("repeat error=%v", err)
	}
}
