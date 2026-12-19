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
	"github.com/rdwh-tech/TelegramUserSupService/internal/broadcasts"
	webtransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

type broadcastStub struct {
	campaign broadcasts.Campaign
	key      uuid.UUID
	message  string
	created  bool
	err      error
}

func (s *broadcastStub) Create(_ context.Context, _ auth.Principal, key uuid.UUID, message string, _ string) (broadcasts.Campaign, bool, error) {
	s.key, s.message = key, message
	return s.campaign, s.created, s.err
}

func (s *broadcastStub) Get(_ context.Context, _ auth.Principal, _ uuid.UUID) (broadcasts.Campaign, error) {
	return s.campaign, s.err
}

func TestBroadcastRoutesMapCampaignAndErrors(t *testing.T) {
	companyID, campaignID, key := uuid.New(), uuid.New(), uuid.New()
	a := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleAdmin}}}
	stub := &broadcastStub{campaign: broadcasts.Campaign{ID: campaignID, CompanyID: companyID,
		MessageText: "Hello clients", Status: "in_progress", TotalRecipients: 2,
		StartedAt: time.Now().UTC(), CreatedAt: time.Now().UTC()}, created: true}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	handler := webtransport.NewHandler(a, nil, nil, log)
	handler.SetBroadcastService(stub)
	router := app.NewRouterWithAuth(nil, time.Second, log, handler)
	path := "/api/broadcasts"
	request := httptest.NewRequest(http.MethodPost, path, strings.NewReader(`{"messageText":"Hello clients"}`))
	request.Header.Set("Idempotency-Key", key.String())
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	var body map[string]any
	if response.Code != http.StatusCreated || json.Unmarshal(response.Body.Bytes(), &body) != nil || body["id"] != campaignID.String() || body["totalRecipients"] != float64(2) || stub.key != key || stub.message != "Hello clients" {
		t.Fatalf("created campaign: status=%d body=%s", response.Code, response.Body.String())
	}
	stub.created = false
	request = httptest.NewRequest(http.MethodPost, path, strings.NewReader(`{"messageText":"Hello clients"}`))
	request.Header.Set("Idempotency-Key", key.String())
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("replay status=%d", response.Code)
	}
	request = httptest.NewRequest(http.MethodGet, path+"/"+campaignID.String(), nil)
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"messageText":"Hello clients"`) {
		t.Fatalf("get campaign: %d %s", response.Code, response.Body.String())
	}
	stub.err = broadcasts.ErrConflict
	request = httptest.NewRequest(http.MethodPost, path, strings.NewReader(`{"messageText":"Changed"}`))
	request.Header.Set("Idempotency-Key", key.String())
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusConflict || !strings.Contains(response.Body.String(), "IDEMPOTENCY_CONFLICT") {
		t.Fatalf("key conflict: %d %s", response.Code, response.Body.String())
	}
	stub.err = broadcasts.ErrForbidden
	request = httptest.NewRequest(http.MethodGet, path+"/"+campaignID.String(), nil)
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusForbidden {
		t.Fatalf("denied campaign read: %d", response.Code)
	}
	request = httptest.NewRequest(http.MethodPost, path, strings.NewReader(`{"messageText":"Hello"}`))
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("missing idempotency key: %d", response.Code)
	}
}
