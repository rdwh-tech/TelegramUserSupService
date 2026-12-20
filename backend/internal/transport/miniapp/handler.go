// Package miniapp registers a client bearer boundary separate from staff and bot auth.
package miniapp

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	api "github.com/rdwh-tech/TelegramUserSupService/internal/miniapp"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type Handler struct {
	service   *api.Service
	proxy     string
	mu        sync.Mutex
	attempts  map[string][]time.Time
	nextSweep time.Time
}

func New(s *api.Service, proxy string) *Handler {
	return &Handler{service: s, proxy: proxy, attempts: make(map[string][]time.Time)}
}
func (h *Handler) allow(key string, now time.Time) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	since := now.Add(-time.Minute)
	if !now.Before(h.nextSweep) {
		for k, v := range h.attempts {
			if !v[len(v)-1].After(since) {
				delete(h.attempts, k)
			}
		}
		h.nextSweep = now.Add(time.Minute)
	}
	list := h.attempts[key]
	for len(list) > 0 && !list[0].After(since) {
		list = list[1:]
	}
	if len(list) >= 30 || len(list) == 0 && len(h.attempts) >= 50000 {
		return false
	}
	h.attempts[key] = append(list, now)
	return true
}
func (h *Handler) address(r *http.Request) string {
	ip, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return r.RemoteAddr
	}
	if h.proxy != "" {
		if forwarded := net.ParseIP(r.Header.Get("X-Real-IP")); forwarded != nil {
			ctx, cancel := context.WithTimeout(r.Context(), time.Second)
			defer cancel()
			addresses, _ := net.DefaultResolver.LookupHost(ctx, h.proxy)
			for _, trusted := range addresses {
				if ip == trusted {
					return forwarded.String()
				}
			}
		}
	}
	return ip
}
func respond(w http.ResponseWriter, r *http.Request, status int, value any, err error) {
	if err == nil {
		httpjson.Write(w, status, value)
		return
	}
	var f api.Fault
	if !errors.As(err, &f) {
		f = "SERVICE_UNAVAILABLE"
	}
	switch f {
	case api.InvalidLaunch, api.Unauthorized, api.Replay:
		status = 401
	case api.StartRequired, api.Unavailable, "ACCESS_DENIED":
		status = 403
	case api.NotFound:
		status = 404
	case api.Invalid, api.Mismatch:
		status = 422
	case "SERVICE_UNAVAILABLE":
		status = 503
	case "RATE_LIMITED":
		status = 429
		w.Header().Set("Retry-After", "60")
	default:
		status = 409
	}
	httpjson.Error(w, status, string(f), string(f), httpjson.RequestID(r.Context()), nil)
}
func decode(w http.ResponseWriter, r *http.Request, dst any) error {
	d := json.NewDecoder(http.MaxBytesReader(w, r.Body, 128<<10))
	d.DisallowUnknownFields()
	if d.Decode(dst) != nil || d.Decode(new(any)) != io.EOF {
		return api.Invalid
	}
	return nil
}

type principalKey struct{}

func principal(r *http.Request) api.ClientPrincipal {
	return r.Context().Value(principalKey{}).(api.ClientPrincipal)
}
func (h *Handler) auth(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p, err := h.service.Authenticate(r.Context(), r.Header.Get("Authorization"))
		if err == nil && r.Method == "POST" {
			if !h.allow(fmt.Sprintf("write:%x", p.Session), time.Now()) {
				err = api.Fault("RATE_LIMITED")
			} else if key, e := uuid.Parse(r.Header.Get("Idempotency-Key")); e != nil || key == uuid.Nil {
				err = api.Invalid
			}
		}
		if err != nil {
			respond(w, r, 0, nil, err)
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), principalKey{}, p)))
	})
}
func (h *Handler) session(w http.ResponseWriter, r *http.Request) {
	var in struct {
		CompanyID uuid.UUID
		InitData  string
	}
	if err := decode(w, r, &in); err != nil {
		respond(w, r, 0, nil, err)
		return
	}
	if !h.allow("launch:"+h.address(r)+":"+in.CompanyID.String(), time.Now()) {
		respond(w, r, 0, nil, api.Fault("RATE_LIMITED"))
		return
	}
	out, err := h.service.Exchange(r.Context(), in.CompanyID, in.InitData)
	respond(w, r, 200, out, err)
}
func validOrigin(r *http.Request) bool {
	site := r.Header.Get("Sec-Fetch-Site")
	if site != "" && site != "same-origin" && site != "none" {
		return false
	}
	origin := r.Header.Get("Origin")
	if origin == "" {
		return true
	}
	u, err := url.Parse(origin)
	if err != nil || u.User != nil || u.Path != "" || u.RawQuery != "" || u.Fragment != "" || !strings.EqualFold(u.Host, r.Host) {
		return false
	}
	if u.Scheme == "https" {
		return true
	}
	return u.Scheme == "http" && r.TLS == nil && (u.Hostname() == "localhost" || net.ParseIP(u.Hostname()).IsLoopback())
}
func sameOrigin(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		if !validOrigin(r) {
			respond(w, r, 0, nil, api.Fault("ACCESS_DENIED"))
			return
		}
		next.ServeHTTP(w, r)
	})
}
func (h *Handler) Routes(r chi.Router) {
	r.Route("/api/miniapp/v1", func(r chi.Router) {
		r.Use(sameOrigin)
		r.Post("/session", h.session)
		r.Group(func(r chi.Router) {
			r.Use(h.auth)
		})
	})
}
