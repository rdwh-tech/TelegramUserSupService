package bot_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	bottransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/bot"
)

type botSettingsStub struct {
	id uuid.UUID
}

func (s *botSettingsStub) BotConfig(_ context.Context, id uuid.UUID) (companies.BotPublicConfig, error) {
	s.id = id
	return companies.BotPublicConfig{CompanyID: id, CompanyName: "Acme", IsCompanyActive: true, WelcomeMessage: "Hello",
		AttachmentLimits: companies.AttachmentLimits{MaxFileSizeBytes: 20971520, PhotoMIMETypes: []string{"image/jpeg"}, DocumentExtensions: []string{".pdf"}}, UpdatedAt: time.Now()}, nil
}
func (s *botSettingsStub) BotFAQs(_ context.Context, id uuid.UUID) ([]companies.FAQ, error) {
	s.id = id
	return []companies.FAQ{{ID: uuid.New(), Question: "Q", Answer: "A", SortOrder: 1}}, nil
}

func TestBotSettingsHandlersRequireServiceTokenAndMapContract(t *testing.T) {
	companyID := uuid.New()
	service := &botSettingsStub{}
	router := chi.NewRouter()
	bottransport.NewHandlerWithSettings(&ticketServiceStub{companyID: companyID}, service, nil).Routes(router)
	call := func(path, token string) *httptest.ResponseRecorder {
		request := httptest.NewRequest(http.MethodGet, path, nil)
		if token != "" {
			request.Header.Set("Authorization", "Bearer "+token)
		}
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		return response
	}
	if response := call("/internal/bot/v1/config", ""); response.Code != http.StatusUnauthorized {
		t.Fatalf("missing token: %d", response.Code)
	}
	response := call("/internal/bot/v1/config", strings.Repeat("t", 40))
	var config map[string]any
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &config) != nil || config["company_id"] != companyID.String() || config["attachment_limits"] == nil || service.id != companyID {
		t.Fatalf("config: %d %s", response.Code, response.Body.String())
	}
	response = call("/internal/bot/v1/faq", strings.Repeat("t", 40))
	var faq struct {
		Items []map[string]any `json:"items"`
	}
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &faq) != nil || len(faq.Items) != 1 || faq.Items[0]["sort_order"] != float64(1) {
		t.Fatalf("FAQ: %d %s", response.Code, response.Body.String())
	}
}
