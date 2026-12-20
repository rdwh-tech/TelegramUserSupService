package miniapp

import (
	"github.com/go-chi/chi/v5"
	api "github.com/rdwh-tech/TelegramUserSupService/internal/miniapp"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestBoundary(t *testing.T) {
	h := New(nil, "")
	now := time.Now()
	for i := 0; i < 31; i++ {
		if h.allow("ip", now) != (i < 30) {
			t.Fatal(i)
		}
	}
	if !h.allow("ip", now.Add(time.Minute)) {
		t.Fatal("locked")
	}
	r := chi.NewRouter()
	h.Routes(r)
	for origin, status := range map[string]int{"https://evil.com": 403, "http://example.org": 403, "https://example.org": 422} {
		w := httptest.NewRecorder()
		req := httptest.NewRequest(http.MethodPost, "https://example.org/api/miniapp/v1/session", nil)
		req.Header.Set("Origin", origin)
		r.ServeHTTP(w, req)
		if w.Code != status || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatal(w.Code)
		}
	}
}

func TestTrustedProxyAndRateResponses(t *testing.T) {
	h := New(nil, "127.0.0.1")
	req := httptest.NewRequest("POST", "https://support.test/", nil)
	req.Header.Set("X-Real-IP", "192.0.2.1")
	req.RemoteAddr = "127.0.0.2:1111"
	if h.address(req) != "127.0.0.2" {
		t.Fatal("untrusted proxy")
	}
	req.RemoteAddr = "127.0.0.1:1111"
	if h.address(req) != "192.0.2.1" {
		t.Fatal("trusted proxy")
	}
	for code, status := range map[api.Fault]int{"RATE_LIMITED": 429, "PAYLOAD_TOO_LARGE": 413, "INVALID_REQUEST": 400, "SERVICE_UNAVAILABLE": 503, api.NotFound: 404} {
		w := httptest.NewRecorder()
		respond(w, req, 0, nil, code)
		if w.Code != status || status == 429 && w.Header().Get("Retry-After") != "60" {
			t.Fatal(w.Code)
		}
	}
}
func TestInvalidPayloads(t *testing.T) {
	for body, want := range map[string]api.Fault{`{`: "INVALID_REQUEST", `{}{}`: "INVALID_REQUEST", `{"role":"admin"}`: api.Invalid, strings.Repeat(" ", 130<<10): "PAYLOAD_TOO_LARGE"} {
		req := httptest.NewRequest("POST", "/", strings.NewReader(body))
		if got := decode(httptest.NewRecorder(), req, &input{}); got != want {
			t.Fatal(got)
		}
	}
}
