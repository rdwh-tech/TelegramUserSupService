package bot_test

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	bottransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/bot"
)

type messageStub struct {
	input    messages.ClientInput
	err      error
	delivery bool
}

func (s *messageStub) CreateClient(_ context.Context, _ uuid.UUID, id uuid.UUID, in messages.ClientInput) (messages.ClientResult, error) {
	s.input = in
	return messages.ClientResult{MessageID: uuid.New(), TicketID: id, TicketStatus: "in_progress", CreatedAt: time.Now()}, s.err
}
func (s *messageStub) Rate(_ context.Context, _ uuid.UUID, id uuid.UUID, score int, _ *string) (messages.Rating, error) {
	return messages.Rating{TicketID: id, Score: score, RatedAt: time.Now()}, s.err
}
func (s *messageStub) Delivery(_ context.Context, _, _ uuid.UUID, delivered bool, _ *int64, _ *string) error {
	s.delivery = delivered
	return s.err
}
func (s *messageStub) OpenBotAttachment(context.Context, uuid.UUID, uuid.UUID) (messages.Attachment, io.ReadCloser, error) {
	return messages.Attachment{}, nil, messages.ErrNotFound
}

func TestBotMessageRoutesDecodeSnakeCaseAndMapConflicts(t *testing.T) {
	stub := &ticketServiceStub{companyID: uuid.New(), ticketID: uuid.New()}
	messageService := &messageStub{}
	h := bottransport.NewHandler(stub, nil)
	h.SetMessageService(messageService)
	router := chi.NewRouter()
	h.Routes(router)
	path := "/internal/bot/v1/tickets/" + stub.ticketID.String() + "/messages"
	request := httptest.NewRequest(http.MethodPost, path, strings.NewReader(`{"type":"text","content":"Hello","telegram_message_id":42,"attachments":[]}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusCreated || messageService.input.TelegramMessageID != 42 {
		t.Fatalf("message: %d %s %+v", response.Code, response.Body.String(), messageService.input)
	}
	messageService.err = messages.ErrClosed
	request = httptest.NewRequest(http.MethodPost, path, strings.NewReader(`{"type":"text","content":"Hello","telegram_message_id":42,"attachments":[]}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusConflict || !strings.Contains(response.Body.String(), "TICKET_CLOSED") {
		t.Fatalf("closed: %d %s", response.Code, response.Body.String())
	}
	messageService.err = nil
	request = httptest.NewRequest(http.MethodPost, "/internal/bot/v1/messages/"+uuid.NewString()+"/delivery", strings.NewReader(`{"delivered":true}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusNoContent || !messageService.delivery {
		t.Fatalf("delivery: %d", response.Code)
	}
}
