package web_test

import (
	"context"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/app"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
	"io"
	"log/slog"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type templateStub struct{ web.TemplateService }

func (templateStub) Create(_ context.Context, _ auth.Principal, _ uuid.UUID, t companies.Template) (companies.Template, error) {
	return t, nil
}
func (templateStub) Replace(_ context.Context, _ auth.Principal, t companies.Template) (companies.Template, error) {
	if t.Version != 1 {
		return t, companies.ErrVersion
	}
	return t, nil
}
func (templateStub) List(_ context.Context, _ auth.Principal, q, category string, archived bool) ([]companies.Template, error) {
	return []companies.Template{{Title: q, Category: category, Archived: archived}}, nil
}
func (templateStub) Render(_ context.Context, _ auth.Principal, ticket, id uuid.UUID, version int) (companies.Draft, error) {
	if ticket == uuid.Nil || id == uuid.Nil || version != 3 {
		return companies.Draft{}, companies.ErrVersion
	}
	return companies.Draft{Source: "Hi", Version: version, Missing: []string{}}, nil
}
func TestTemplateHTTP(t *testing.T) {
	id := uuid.New()
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	h := web.NewHandler(&ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &id, Role: auth.RoleAdmin}}}, nil, nil, logger)
	h.SetTemplateService(templateStub{})
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, logger, h)
	const path = "/api/company/reply-templates"
	for _, tc := range []struct {
		method, path, body string
		status             int
		want               string
	}{
		{"POST", path, "{", 422, "VALIDATION"},
		{"POST", "/api/format/preview", "{", 422, "VALIDATION"},
		{"POST", "/api/tickets/" + id.String() + "/reply-templates/bad/render", "{}", 422, "VALIDATION"},
		{"POST", "/api/format/preview", `{"source":"{{first_name}}","target":"message"}`, 422, "UNRESOLVED_VARIABLE"},
		{"GET", path + "?q=Test&category=FAQ&archived=true", "", 200, `"archived":true`},
		{"GET", path + "?archived=no", "", 422, "VALIDATION"},
		{"POST", "/api/tickets/" + id.String() + "/reply-templates/" + uuid.NewString() + "/render", `{"version":3}`, 200, `"missing":[]`},
		{"PUT", path + "/" + id.String(), `{"version":1}`, 422, "VALIDATION"},
		{"POST", "/api/format/preview", `{"source":"👋 **Hi**","target":"message"}`, 200, `"offset":3`},
		{"POST", "/api/format/preview", `{"source":"[x](javascript:x)","target":"faq"}`, 422, "UNSAFE_LINK"},
		{"POST", path, `{"title":"Test","category":"A","source":"ok"}`, 201, `"title":"Test"`},
		{"PUT", path + "/" + id.String(), `{"title":"Test","category":"A","source":"ok","version":1,"archived":true}`, 200, `"archived":true`},
		{"PUT", path + "/" + id.String(), `{"version":2,"archived":false}`, 409, "VERSION_CONFLICT"},
	} {
		r := httptest.NewRequest(tc.method, tc.path, strings.NewReader(tc.body))
		r.Header.Set("Idempotency-Key", id.String())
		w := httptest.NewRecorder()
		router.ServeHTTP(w, r)
		if w.Code != tc.status || !strings.Contains(w.Body.String(), tc.want) {
			t.Fatalf("%s %d %s", tc.path, w.Code, w.Body.String())
		}
	}
}
