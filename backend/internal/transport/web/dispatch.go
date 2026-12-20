package web

import (
	"context"
	"errors"
	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
	"net/http"
)

type DispatchService interface {
	Settings(context.Context, dispatch.Actor, string, int64) (dispatch.Settings, error)
	Operators(context.Context, dispatch.Actor) ([]dispatch.Presence, error)
	Desk(context.Context, dispatch.Actor, bool, string, int64) (dispatch.Desk, error)
	Decide(context.Context, dispatch.Actor, uuid.UUID, uuid.UUID, bool) (dispatch.Decision, error)
	Release(context.Context, dispatch.Actor, uuid.UUID, uuid.UUID, uuid.UUID, string) (dispatch.Released, error)
}

func (h *Handler) SetDispatch(s DispatchService) { h.dispatch = s }
func dispatchActor(r *http.Request) dispatch.Actor {
	u := principal(r).User
	if u.CompanyID == nil || u.IsBlocked {
		return dispatch.Actor{}
	}
	return dispatch.Actor{Company: *u.CompanyID, ID: u.ID, Role: string(u.Role)}
}
func dispatchReply(w http.ResponseWriter, r *http.Request, data any, err error) {
	if err == nil {
		httpjson.Write(w, 200, data)
		return
	}
	var f dispatch.Fault
	if !errors.As(err, &f) {
		writeError(w, r, err)
		return
	}
	status := 409
	switch f {
	case dispatch.Denied:
		status = 403
	case dispatch.Invalid:
		status = 422
	case dispatch.NotFound:
		status = 404
	}
	httpjson.Error(w, status, string(f), string(f), requestID(r), nil)
}
func (h *Handler) dispatchRoutes(r chi.Router) {
	for _, action := range []string{"accept", "skip"} {
		r.Post("/api/operator/offers/{offerId}/"+action, func(w http.ResponseWriter, r *http.Request) {
			id, _ := uuid.Parse(chi.URLParam(r, "offerId"))
			key, _ := uuid.Parse(r.Header.Get("Idempotency-Key"))
			if id == uuid.Nil || key == uuid.Nil {
				dispatchReply(w, r, nil, dispatch.Invalid)
				return
			}
			out, err := h.dispatch.Decide(r.Context(), dispatchActor(r), key, id, action == "accept")
			dispatchReply(w, r, out, err)
		})
	}
	r.Post("/api/tickets/{ticketId}/release", func(w http.ResponseWriter, r *http.Request) {
		id, _ := uuid.Parse(chi.URLParam(r, "ticketId"))
		key, _ := uuid.Parse(r.Header.Get("Idempotency-Key"))
		var in struct {
			AssignmentID uuid.UUID
			Reason       string
		}
		if id == uuid.Nil || key == uuid.Nil || decode(r, &in) != nil {
			dispatchReply(w, r, nil, dispatch.Invalid)
			return
		}
		out, err := h.dispatch.Release(r.Context(), dispatchActor(r), key, id, in.AssignmentID, in.Reason)
		dispatchReply(w, r, out, err)
	})
	const company = "/api/company/dispatch"
	const desk = "/api/operator/dispatch"
	settings := func(w http.ResponseWriter, r *http.Request) {
		var in struct {
			Mode    string
			Version int64
		}
		if r.Method == "PUT" && (decode(r, &in) != nil || in.Mode == "") {
			dispatchReply(w, r, nil, dispatch.Invalid)
			return
		}
		v, err := h.dispatch.Settings(r.Context(), dispatchActor(r), in.Mode, in.Version)
		dispatchReply(w, r, v, err)
	}
	r.Get(company, settings)
	r.Put(company, settings)
	r.Get(company+"/operators", func(w http.ResponseWriter, r *http.Request) {
		v, err := h.dispatch.Operators(r.Context(), dispatchActor(r))
		dispatchReply(w, r, v, err)
	})
	state := func(w http.ResponseWriter, r *http.Request) {
		var in struct {
			Availability string
			Version      int64
		}
		if r.Method == "PUT" && (decode(r, &in) != nil || in.Availability == "" || in.Version < 1) {
			dispatchReply(w, r, nil, dispatch.Invalid)
			return
		}
		v, err := h.dispatch.Desk(r.Context(), dispatchActor(r), r.Method == "POST", in.Availability, in.Version)
		dispatchReply(w, r, v, err)
	}
	r.Get(desk, state)
	r.Post(desk+"/heartbeat", state)
	r.Put(desk+"/availability", state)
}
