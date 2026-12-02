package bot_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	bottransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/bot"
)

type ticketServiceStub struct {
	companyID uuid.UUID
	input     tickets.CreateInput
	ticketID  uuid.UUID
	err       error
}

func (s *ticketServiceStub) AuthenticateBot(_ context.Context, token string) (uuid.UUID, error) {
	if token != strings.Repeat("t", 40) {
		return uuid.Nil, tickets.ErrInvalidServiceToken
	}
	return s.companyID, nil
}
func (s *ticketServiceStub) UpsertBotClient(_ context.Context, _ uuid.UUID, in tickets.ClientInput) (tickets.BotClientResult, error) {
	return tickets.BotClientResult{ClientID: s.ticketID, TelegramUserID: in.TelegramUserID, Created: true}, s.err
}
func (s *ticketServiceStub) GetBotClientContext(context.Context, uuid.UUID, int64) (tickets.BotClientContext, error) {
	return tickets.BotClientContext{}, s.err
}
func (s *ticketServiceStub) CreateBotTicket(_ context.Context, _ uuid.UUID, in tickets.CreateInput) (tickets.BotTicketResult, error) {
	s.input = in
	return tickets.BotTicketResult{TicketID: s.ticketID, Status: "new", EscalationLevel: "l1"}, s.err
}
func (s *ticketServiceStub) ReopenBotTicket(_ context.Context, _ uuid.UUID, ticketID uuid.UUID) (tickets.BotTicketResult, error) {
	s.ticketID = ticketID
	return tickets.BotTicketResult{TicketID: ticketID, Status: "new", EscalationLevel: "l1"}, s.err
}

func TestBotTicketEndpointsAuthenticateDecodeAndMap(t *testing.T) {
	stub := &ticketServiceStub{companyID: uuid.New(), ticketID: uuid.New()}
	router := chi.NewRouter()
	bottransport.NewHandler(stub, nil).Routes(router)
	key := uuid.New()
	url := "/internal/bot/v1/tickets"
	request := httptest.NewRequest(http.MethodPost, url, strings.NewReader(`{"telegram_user_id":11,"telegram_chat_id":22,"full_name":"Client"}`))
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnauthorized {
		t.Fatalf("missing token: %d", response.Code)
	}
	request = httptest.NewRequest(http.MethodPost, url, strings.NewReader(`{"telegram_user_id":11,"telegram_chat_id":22,"full_name":"Client"}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	request.Header.Set("Idempotency-Key", key.String())
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusCreated || stub.input.TelegramUserID != 11 || stub.input.IdempotencyKey != key {
		t.Fatalf("creation: status=%d body=%s input=%+v", response.Code, response.Body.String(), stub.input)
	}
	stub.err = &tickets.ClientActiveError{TicketID: stub.ticketID, TicketNumber: 7, Status: "new"}
	request = httptest.NewRequest(http.MethodPost, url, strings.NewReader(`{"telegram_user_id":11,"telegram_chat_id":22,"full_name":"Client"}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	request.Header.Set("Idempotency-Key", key.String())
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusConflict || !strings.Contains(response.Body.String(), "CLIENT_ACTIVE_TICKET_EXISTS") || !strings.Contains(response.Body.String(), stub.ticketID.String()) {
		t.Fatalf("active client: status=%d body=%s", response.Code, response.Body.String())
	}
	stub.err = nil
	request = httptest.NewRequest(http.MethodPost, url+"/"+stub.ticketID.String()+"/reopen", nil)
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("reopen: %d %s", response.Code, response.Body.String())
	}
}

func TestBotClientEndpoints(t *testing.T) {
	stub := &ticketServiceStub{companyID: uuid.New(), ticketID: uuid.New()}
	router := chi.NewRouter()
	bottransport.NewHandler(stub, nil).Routes(router)
	url := "/internal/bot/v1/clients/123"
	request := httptest.NewRequest(http.MethodPut, url, strings.NewReader(`{"telegram_chat_id":456,"full_name":"Client"}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"created":true`) || !strings.Contains(response.Body.String(), `"telegram_user_id":123`) {
		t.Fatalf("client upsert: status=%d body=%s", response.Code, response.Body.String())
	}
	request = httptest.NewRequest(http.MethodGet, url+"/context", nil)
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"active_ticket":null`) || !strings.Contains(response.Body.String(), `"pending_rating":null`) {
		t.Fatalf("unknown client context: status=%d body=%s", response.Code, response.Body.String())
	}
	request = httptest.NewRequest(http.MethodPut, "/internal/bot/v1/clients/invalid", strings.NewReader(`{"telegram_chat_id":456,"full_name":"Client"}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("invalid client ID: status=%d body=%s", response.Code, response.Body.String())
	}
	request = httptest.NewRequest(http.MethodPut, url, strings.NewReader(`{"telegram_chat_id":456,"unknown":"value"}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("invalid client body: status=%d body=%s", response.Code, response.Body.String())
	}
}
