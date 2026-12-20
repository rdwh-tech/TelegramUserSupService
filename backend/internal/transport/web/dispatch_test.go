package web_test

import (
	"context"
	"io"
	"log/slog"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/app"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

type deskStub struct{ web.DispatchService }

func (deskStub) Desk(_ context.Context, a dispatch.Actor, beat bool, _ string, _ int64) (dispatch.Desk, error) {
	if !beat || a.Role != "operator_l1" {
		return dispatch.Desk{}, dispatch.Denied
	}
	return dispatch.Desk{Presence: dispatch.Presence{Online: true}}, nil
}
func (deskStub) Decide(_ context.Context, _ dispatch.Actor, key, id uuid.UUID, accept bool) (dispatch.Decision, error) {
	if !accept {
		return dispatch.Decision{}, dispatch.Fault("SKIP_LIMIT_REACHED")
	}
	return dispatch.Decision{OfferID: id, Outcome: "accepted"}, nil
}
func (deskStub) Settings(_ context.Context, _ dispatch.Actor, mode string, version int64) (dispatch.Settings, error) {
	if version > 0 {
		return dispatch.Settings{}, dispatch.Conflict
	}
	return dispatch.Settings{Mode: "manual", Version: 1}, nil
}
func (deskStub) Operators(context.Context, dispatch.Actor) ([]dispatch.Presence, error) {
	return nil, dispatch.Denied
}
func (deskStub) Release(context.Context, dispatch.Actor, uuid.UUID, uuid.UUID, uuid.UUID, string) (dispatch.Released, error) {
	return dispatch.Released{}, dispatch.NotFound
}
func TestDispatchHTTP(t *testing.T) {
	id := uuid.New()
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	h := web.NewHandler(&ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &id, ID: uuid.New(), Role: auth.RoleOperatorL1}}}, nil, nil, log)
	h.SetDispatch(deskStub{})
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log, h)
	offer := "/api/operator/offers/" + id.String()
	for _, tc := range []struct {
		path, key string
		status    int
		want      string
	}{
		{offer + "/accept", "bad", 422, "VALIDATION_ERROR"},
		{offer + "/accept", uuid.NewString(), 200, id.String()},
		{offer + "/skip", uuid.NewString(), 409, "SKIP_LIMIT_REACHED"},
		{"/api/operator/dispatch/heartbeat", "", 200, `"online":true`},
		{"/api/tickets/" + id.String() + "/release", "", 422, "VALIDATION_ERROR"},
	} {
		r := httptest.NewRequest("POST", tc.path, nil)
		r.Header.Set("Idempotency-Key", tc.key)
		w := httptest.NewRecorder()
		router.ServeHTTP(w, r)
		if w.Code != tc.status || !strings.Contains(w.Body.String(), tc.want) {
			t.Fatal(tc, w.Code, w.Body.String())
		}
	}

	for _, tc := range []struct {
		method, path, body string
		status             int
		want               string
	}{
		{"GET", "/company/dispatch", "", 200, `"mode":"manual"`},
		{"GET", "/company/dispatch/operators", "", 403, "ACCESS_DENIED"},
		{"PUT", "/company/dispatch", "{}", 422, "VALIDATION_ERROR"},
		{"PUT", "/company/dispatch", `{"mode":"auto","version":1}`, 409, "VERSION_CONFLICT"},
		{"PUT", "/operator/dispatch/availability", "{}", 422, "VALIDATION_ERROR"},
		{"POST", "/tickets/" + id.String() + "/release", `{"assignmentId":"` + id.String() + `","reason":"offline"}`, 404, "NOT_FOUND"},
	} {
		r := httptest.NewRequest(tc.method, "/api"+tc.path, strings.NewReader(tc.body))
		r.Header.Set("Idempotency-Key", uuid.NewString())
		w := httptest.NewRecorder()
		router.ServeHTTP(w, r)
		if w.Code != tc.status || !strings.Contains(w.Body.String(), tc.want) {
			t.Fatal(tc, w.Code, w.Body.String())
		}
	}
}
