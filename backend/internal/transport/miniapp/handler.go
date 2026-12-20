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
	"strconv"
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
	case "INVALID_REQUEST":
		status = 400
	case "PAYLOAD_TOO_LARGE":
		status = 413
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
	var details map[string]any
	if f == api.Invalid {
		details = map[string]any{"fields": map[string]string{"request": "invalid"}}
	}
	httpjson.Error(w, status, string(f), string(f), httpjson.RequestID(r.Context()), details)
}
func decode(w http.ResponseWriter, r *http.Request, dst any) error {
	d := json.NewDecoder(http.MaxBytesReader(w, r.Body, 128<<10))
	d.DisallowUnknownFields()
	if e := d.Decode(dst); e != nil {
		var syntax *json.SyntaxError
		var large *http.MaxBytesError
		if errors.As(e, &large) {
			return api.Fault("PAYLOAD_TOO_LARGE")
		}
		if errors.As(e, &syntax) || errors.Is(e, io.ErrUnexpectedEOF) {
			return api.Fault("INVALID_REQUEST")
		}
		return api.Invalid
	}
	if d.Decode(new(any)) != io.EOF {
		return api.Fault("INVALID_REQUEST")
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
			r.Post("/tickets/{ticketId}/messages", h.send)
			r.Get("/tickets/{ticketId}/messages", h.history)
			r.Get("/attachments/{attachmentId}/file", h.download)
			r.Get("/home", h.read)
			r.Get("/faq", h.read)
			r.Get("/announcements", h.read)
			r.Get("/tickets/{ticketId}", h.read)
			r.Post("/tickets", h.write)
			r.Post("/tickets/{ticketId}/reopen", h.write)
			r.Post("/tickets/{ticketId}/rating", h.write)
		})
	})
}
func ticketID(r *http.Request) uuid.UUID { id, _ := uuid.Parse(chi.URLParam(r, "ticketId")); return id }
func command(r *http.Request, cycle int) api.Command {
	return api.Command{Key: uuid.MustParse(r.Header.Get("Idempotency-Key")), ID: ticketID(r), Cycle: cycle}
}
func page(r *http.Request) (int, error) {
	q, e := url.ParseQuery(r.URL.RawQuery)
	if e != nil {
		return 0, api.Invalid
	}
	for _, v := range q {
		if len(v) != 1 || v[0] == "" {
			return 0, api.Invalid
		}
	}
	if !q.Has("limit") {
		return 30, nil
	}
	n, e := strconv.Atoi(q.Get("limit"))
	if e != nil || n < 1 || n > 100 {
		return 0, api.Invalid
	}
	return n, nil
}
func (h *Handler) read(w http.ResponseWriter, r *http.Request) {
	var out any
	var e error
	ctx, p := r.Context(), principal(r)
	switch chi.RouteContext(ctx).RoutePattern() {
	case "/api/miniapp/v1/home":
		out, e = h.service.Home(ctx, p)
	case "/api/miniapp/v1/faq":
		out, e = h.service.FAQ(ctx, p)
	case "/api/miniapp/v1/announcements":
		var limit int
		limit, e = page(r)
		if e == nil {
			out, e = h.service.Feed(ctx, p, limit, r.URL.Query().Get("cursor"))
		}
	default:
		out, e = h.service.Ticket(ctx, p, ticketID(r))
	}
	respond(w, r, 200, out, e)
}
func (h *Handler) write(w http.ResponseWriter, r *http.Request) {
	var out any
	var e error
	ctx, p := r.Context(), principal(r)
	status := 201
	switch {
	case strings.HasSuffix(r.URL.Path, "/rating"):
		var in struct{ Cycle, Score int }
		e = decode(w, r, &in)
		if e == nil {
			if in.Cycle < 1 {
				e = api.Invalid
			} else {
				out, e = h.service.Rate(ctx, p, command(r, in.Cycle), in.Score)
			}
		}
	case strings.HasSuffix(r.URL.Path, "/reopen"):
		var in struct{ Cycle int }
		status = 200
		e = decode(w, r, &in)
		if e == nil {
			if in.Cycle < 1 {
				e = api.Invalid
			} else {
				out, e = h.service.Open(ctx, p, command(r, in.Cycle), true)
			}
		}
	default:
		if r.ContentLength != 0 {
			e = api.Invalid
		} else {
			out, e = h.service.Open(ctx, p, command(r, 0), false)
		}
	}
	respond(w, r, status, out, e)
}
