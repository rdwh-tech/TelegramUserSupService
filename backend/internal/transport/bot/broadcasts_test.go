package bot_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/broadcasts"
	bottransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/bot"
)

type broadcastStub struct {
	companyID, campaignID uuid.UUID
	cursor                string
	limit                 int
	sent, failed          int
	finished              bool
	err                   error
}

func (s *broadcastStub) Recipients(_ context.Context, companyID, campaignID uuid.UUID, cursor string, limit int) (broadcasts.RecipientPage, error) {
	s.companyID, s.campaignID, s.cursor, s.limit = companyID, campaignID, cursor, limit
	return broadcasts.RecipientPage{Items: []broadcasts.Recipient{{ClientID: uuid.New(), TelegramChatID: 123}}}, s.err
}

func (s *broadcastStub) Progress(_ context.Context, companyID, campaignID uuid.UUID, sent, failed int, finished bool) error {
	s.companyID, s.campaignID, s.sent, s.failed, s.finished = companyID, campaignID, sent, failed, finished
	return s.err
}

func TestBotBroadcastRoutesAuthenticateAndDecode(t *testing.T) {
	companyID, campaignID := uuid.New(), uuid.New()
	stub := &broadcastStub{}
	handler := bottransport.NewHandler(&ticketServiceStub{companyID: companyID}, nil)
	handler.SetBroadcastService(stub)
	router := chi.NewRouter()
	handler.Routes(router)
	path := "/internal/bot/v1/broadcasts/" + campaignID.String()
	response := httptest.NewRecorder()
	router.ServeHTTP(response, httptest.NewRequest(http.MethodGet, path+"/recipients", nil))
	if response.Code != http.StatusUnauthorized {
		t.Fatalf("unauthenticated recipient request: %d", response.Code)
	}
	request := httptest.NewRequest(http.MethodGet, path+"/recipients?cursor=opaque&limit=2", nil)
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || stub.companyID != companyID || stub.campaignID != campaignID || stub.cursor != "opaque" || stub.limit != 2 || !strings.Contains(response.Body.String(), `"telegram_chat_id":123`) {
		t.Fatalf("recipients: %d %s %+v", response.Code, response.Body.String(), stub)
	}
	request = httptest.NewRequest(http.MethodPost, path+"/progress", strings.NewReader(`{"sent":2,"failed":1,"finished":true}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusNoContent || stub.sent != 2 || stub.failed != 1 || !stub.finished {
		t.Fatalf("progress: %d %+v", response.Code, stub)
	}
	request = httptest.NewRequest(http.MethodPost, path+"/progress", strings.NewReader(`{"sent":2,"failed":1}`))
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("missing progress field: %d", response.Code)
	}
	request = httptest.NewRequest(http.MethodGet, path+"/recipients?limit=501", nil)
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("oversized page: %d", response.Code)
	}
	stub.err = broadcasts.ErrNotFound
	request = httptest.NewRequest(http.MethodGet, path+"/recipients", nil)
	request.Header.Set("Authorization", "Bearer "+strings.Repeat("t", 40))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusNotFound || !strings.Contains(response.Body.String(), "CAMPAIGN_NOT_FOUND") {
		t.Fatalf("unknown campaign: %d %s", response.Code, response.Body.String())
	}
}
