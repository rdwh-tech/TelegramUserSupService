package web_test

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/app"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	webtransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

type ticketAuthStub struct {
	authStub
	principal auth.Principal
}

func (s *ticketAuthStub) Authenticate(context.Context, string, bool) (auth.Principal, error) {
	return s.principal, nil
}

type ticketServiceStub struct {
	line   string
	result []tickets.Ticket
	getErr error
	reason *string
	notes  *string
}

func (s *ticketServiceStub) ListQueue(_ context.Context, _ auth.Principal, line string) ([]tickets.Ticket, error) {
	s.line = line
	return s.result, nil
}
func (*ticketServiceStub) MyActive(context.Context, auth.Principal) (*tickets.Ticket, error) {
	return nil, nil
}
func (s *ticketServiceStub) Get(context.Context, auth.Principal, uuid.UUID) (tickets.Ticket, error) {
	return tickets.Ticket{}, s.getErr
}
func (s *ticketServiceStub) Assign(context.Context, auth.Principal, uuid.UUID) (tickets.Ticket, error) {
	return tickets.Ticket{}, s.getErr
}
func (s *ticketServiceStub) Escalate(_ context.Context, _ auth.Principal, _ uuid.UUID, reason *string) (tickets.Ticket, error) {
	s.reason = reason
	return tickets.Ticket{}, s.getErr
}
func (s *ticketServiceStub) Close(_ context.Context, _ auth.Principal, _ uuid.UUID, notes *string) (tickets.Ticket, error) {
	s.notes = notes
	return tickets.Ticket{}, s.getErr
}
func (s *ticketServiceStub) Search(context.Context, auth.Principal, tickets.SearchFilter) ([]tickets.Ticket, error) {
	return s.result, s.getErr
}
func (s *ticketServiceStub) Archive(context.Context, auth.Principal, tickets.SearchFilter) ([]tickets.Ticket, error) {
	return s.result, s.getErr
}
func (s *ticketServiceStub) History(context.Context, auth.Principal, uuid.UUID) ([]tickets.StatusChange, error) {
	return nil, s.getErr
}
func (s *ticketServiceStub) WaitForClient(context.Context, auth.Principal, uuid.UUID) (tickets.Ticket, error) {
	return tickets.Ticket{Status: "waiting_client"}, s.getErr
}

func TestTicketQueueMapsDTOAndError(t *testing.T) {
	companyID, ticketID, clientID := uuid.New(), uuid.New(), uuid.New()
	a := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleOperatorL1}}}
	s := &ticketServiceStub{result: []tickets.Ticket{{ID: ticketID, CompanyID: companyID, ClientID: clientID, Client: tickets.Client{ID: clientID, CompanyID: companyID, CreatedAt: time.Now()}, Status: "new", EscalationLevel: "l1"}}, getErr: tickets.ErrNotFound}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log, webtransport.NewHandlerWithTickets(a, nil, nil, s, log))
	request := httptest.NewRequest(http.MethodGet, "/api/tickets/queue/l1", nil)
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	var body []map[string]any
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &body) != nil || len(body) != 1 || body[0]["id"] != ticketID.String() || s.line != "l1" {
		t.Fatalf("queue response: status=%d body=%s", response.Code, response.Body.String())
	}
	request = httptest.NewRequest(http.MethodGet, "/api/tickets/"+ticketID.String(), nil)
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusNotFound {
		t.Fatalf("ticket response: status=%d body=%s", response.Code, response.Body.String())
	}
	s.getErr = tickets.ErrActiveExists
	request = httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/assign", nil)
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusConflict || !strings.Contains(response.Body.String(), "ACTIVE_TICKET_EXISTS") {
		t.Fatalf("assign response: status=%d body=%s", response.Code, response.Body.String())
	}
}

func TestTicketTransitionHandlersDecodeAndMapErrors(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	a := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleOperatorL1}}}
	s := &ticketServiceStub{getErr: tickets.ErrAccessDenied}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log, webtransport.NewHandlerWithTickets(a, nil, nil, s, log))
	request := httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/escalate", strings.NewReader(`{"reason":"Need L2"}`))
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || s.reason == nil || *s.reason != "Need L2" {
		t.Fatalf("escalate response=%d body=%s reason=%v", response.Code, response.Body.String(), s.reason)
	}
	request = httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/close", strings.NewReader(`{"resolutionNotes":"Done"}`))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || s.notes == nil || *s.notes != "Done" {
		t.Fatalf("close response=%d body=%s notes=%v", response.Code, response.Body.String(), s.notes)
	}
	request = httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/close", strings.NewReader(`{"unknown":true}`))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnprocessableEntity || !strings.Contains(response.Body.String(), "VALIDATION_ERROR") {
		t.Fatalf("invalid body response=%d body=%s", response.Code, response.Body.String())
	}
}

func TestTicketArchiveSearchAndHistoryHandlers(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	a := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleAdmin}}}
	s := &ticketServiceStub{result: []tickets.Ticket{{ID: ticketID, CompanyID: companyID, ClientID: uuid.New(), Client: tickets.Client{ID: uuid.New(), CompanyID: companyID}, Status: "closed"}}}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log, webtransport.NewHandlerWithTickets(a, nil, nil, s, log))
	for _, tc := range []struct {
		path string
		want int
	}{
		{"/api/tickets/archive", 200}, {"/api/tickets/search?status=closed&limit=10", 200},
		{"/api/tickets/" + ticketID.String() + "/history", 200}, {"/api/tickets/search?ticketId=invalid", 422},
		{"/api/tickets/archive?status=new", 422},
	} {
		request := httptest.NewRequest(http.MethodGet, tc.path, nil)
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		if response.Code != tc.want {
			t.Fatalf("%s: %d %s", tc.path, response.Code, response.Body.String())
		}
	}
}

func TestWaitForClientHandler(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	a := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleOperatorL1}}}
	s := &ticketServiceStub{}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log, webtransport.NewHandlerWithTickets(a, nil, nil, s, log))
	request := httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/wait-client", nil)
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"status":"waiting_client"`) { t.Fatalf("wait: %d %s", response.Code, response.Body.String()) }
	s.getErr = tickets.ErrTransitionForbidden
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusConflict { t.Fatalf("repeated wait: %d %s", response.Code, response.Body.String()) }
}
