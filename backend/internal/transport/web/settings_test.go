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
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	webtransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

type settingsServiceStub struct {
	companyID uuid.UUID
	config    companies.BotSettings
	faq       companies.FAQ
	patch     companies.BotSettingsPatch
	faqPatch  companies.FAQPatch
	deleted   uuid.UUID
	err       error
}

func (s *settingsServiceStub) GetCompany(context.Context, auth.Principal) (companies.Company, error) {
	return companies.Company{ID: s.companyID}, s.err
}
func (s *settingsServiceStub) UpdateCompany(context.Context, auth.Principal, companies.CompanyPatch) (companies.Company, error) {
	return companies.Company{ID: s.companyID}, s.err
}
func (s *settingsServiceStub) GetSchedule(context.Context, auth.Principal) ([]companies.Schedule, error) {
	return nil, s.err
}
func (s *settingsServiceStub) UpdateSchedule(context.Context, auth.Principal, []companies.SchedulePatch) ([]companies.Schedule, error) {
	return nil, s.err
}
func (s *settingsServiceStub) GetSLA(context.Context, auth.Principal) (companies.SLA, error) {
	return companies.SLA{}, s.err
}
func (s *settingsServiceStub) UpdateSLA(context.Context, auth.Principal, companies.SLAPatch) (companies.SLA, error) {
	return companies.SLA{}, s.err
}

func (s *settingsServiceStub) GetBotSettings(context.Context, auth.Principal) (companies.BotSettings, error) {
	return s.config, s.err
}
func (s *settingsServiceStub) UpdateBotSettings(_ context.Context, _ auth.Principal, patch companies.BotSettingsPatch) (companies.BotSettings, error) {
	s.patch = patch
	return s.config, s.err
}
func (s *settingsServiceStub) ListFAQs(context.Context, auth.Principal) ([]companies.FAQ, error) {
	return []companies.FAQ{s.faq}, s.err
}
func (s *settingsServiceStub) CreateFAQ(_ context.Context, _ auth.Principal, q, a string, order int, _ string) (companies.FAQ, error) {
	s.faq.Question, s.faq.Answer, s.faq.SortOrder = q, a, order
	return s.faq, s.err
}
func (s *settingsServiceStub) UpdateFAQ(_ context.Context, _ auth.Principal, _ uuid.UUID, patch companies.FAQPatch) (companies.FAQ, error) {
	s.faqPatch = patch
	return s.faq, s.err
}
func (s *settingsServiceStub) DeleteFAQ(_ context.Context, _ auth.Principal, id uuid.UUID) error {
	s.deleted = id
	return s.err
}

func TestCompanySettingsHandlers(t *testing.T) {
	id, faqID := uuid.New(), uuid.New()
	authn := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &id, Role: auth.RoleAdmin}}}
	s := &settingsServiceStub{companyID: id, config: companies.BotSettings{ID: uuid.New(), CompanyID: id, TokenHash: "secret-hash", WelcomeMessage: "Hello", CreatedAt: time.Now(), UpdatedAt: time.Now()},
		faq: companies.FAQ{ID: faqID, CompanyID: id, Question: "Q", Answer: "A", IsActive: true, CreatedAt: time.Now(), UpdatedAt: time.Now()}}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, logger, webtransport.NewHandlerWithSettings(authn, nil, nil, nil, s, logger))
	call := func(method, path, body string) *httptest.ResponseRecorder {
		request := httptest.NewRequest(method, path, strings.NewReader(body))
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		return response
	}
	response := call(http.MethodGet, "/api/company/bot", "")
	var config map[string]any
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &config) != nil || config["botToken"] != "********" || strings.Contains(response.Body.String(), "secret-hash") {
		t.Fatalf("bot config: %d %s", response.Code, response.Body.String())
	}
	response = call(http.MethodPut, "/api/company/bot", `{"botToken":"123456789:ABCDEFGHIJKLMNOPQRSTUV","welcomeMessage":"Hi"}`)
	if response.Code != http.StatusOK || s.patch.Token == nil || s.patch.WelcomeMessage == nil {
		t.Fatalf("bot update: %d %s", response.Code, response.Body.String())
	}
	response = call(http.MethodGet, "/api/company/faqs", "")
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"sortOrder":0`) {
		t.Fatalf("FAQ list: %d %s", response.Code, response.Body.String())
	}
	response = call(http.MethodPost, "/api/company/faqs", `{"question":"Question","answer":"Answer","sortOrder":2}`)
	if response.Code != http.StatusCreated || s.faq.SortOrder != 2 {
		t.Fatalf("FAQ create: %d %s", response.Code, response.Body.String())
	}
	response = call(http.MethodPut, "/api/company/faqs/"+faqID.String(), `{"isActive":false}`)
	if response.Code != http.StatusOK || s.faqPatch.IsActive == nil || *s.faqPatch.IsActive {
		t.Fatalf("FAQ update: %d %s", response.Code, response.Body.String())
	}
	response = call(http.MethodDelete, "/api/company/faqs/"+faqID.String(), "")
	if response.Code != http.StatusNoContent || s.deleted != faqID {
		t.Fatalf("FAQ delete: %d %s", response.Code, response.Body.String())
	}
	response = call(http.MethodDelete, "/api/company/faqs/invalid", "")
	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("invalid FAQ ID: %d", response.Code)
	}
}

func TestCompanyProfileScheduleAndSLAHandlers(t *testing.T) {
	id := uuid.New()
	authn := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &id, Role: auth.RoleAdmin}}}
	s := &settingsServiceStub{companyID: id}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, logger, webtransport.NewHandlerWithSettings(authn, nil, nil, nil, s, logger))
	for _, tc := range []struct {
		method, path, body string
		want               int
	}{
		{http.MethodGet, "/api/company", "", 200},
		{http.MethodPut, "/api/company", `{"name":"Updated"}`, 200},
		{http.MethodGet, "/api/company/schedule", "", 200},
		{http.MethodPut, "/api/company/schedule", `[{"dayOfWeek":1,"isWorkingDay":false}]`, 200},
		{http.MethodGet, "/api/company/sla", "", 200},
		{http.MethodPut, "/api/company/sla", `{"frtLimitMinutesL1":15,"ttrLimitMinutesL1":120}`, 200},
		{http.MethodPut, "/api/company/sla", `{"unknown":true}`, 422},
	} {
		request := httptest.NewRequest(tc.method, tc.path, strings.NewReader(tc.body))
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		if response.Code != tc.want {
			t.Fatalf("%s %s: %d %s", tc.method, tc.path, response.Code, response.Body.String())
		}
	}
}
