package miniapp

import (
	"github.com/go-chi/chi/v5"
	"net/http"
	"net/http/httptest"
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
