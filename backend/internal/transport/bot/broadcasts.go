package bot

import (
	"context"
	"errors"
	"net/http"
	"strconv"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/broadcasts"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type BroadcastService interface {
	Recipients(context.Context, uuid.UUID, uuid.UUID, string, int) (broadcasts.RecipientPage, error)
	Progress(context.Context, uuid.UUID, uuid.UUID, int, int, bool) error
}

func (h *Handler) broadcastRoutes(r chi.Router) {
	r.Get("/internal/bot/v1/broadcasts/{campaign_id}/recipients", h.broadcastRecipients)
	r.Post("/internal/bot/v1/broadcasts/{campaign_id}/progress", h.broadcastProgress)
}

func broadcastID(r *http.Request) (uuid.UUID, error) {
	id, err := uuid.Parse(chi.URLParam(r, "campaign_id"))
	if err != nil || id == uuid.Nil {
		return uuid.Nil, broadcasts.ErrValidation
	}
	return id, nil
}

func (h *Handler) broadcastRecipients(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	campaignID, err := broadcastID(r)
	if err != nil {
		writeBroadcastError(w, r, err)
		return
	}
	limit := 500
	if r.URL.Query().Has("limit") {
		limit, err = strconv.Atoi(r.URL.Query().Get("limit"))
		if err != nil {
			writeBroadcastError(w, r, broadcasts.ErrValidation)
			return
		}
	}
	if limit < 1 || limit > 500 {
		writeBroadcastError(w, r, broadcasts.ErrValidation)
		return
	}
	page, err := h.broadcasts.Recipients(r.Context(), companyID, campaignID, r.URL.Query().Get("cursor"), limit)
	if err != nil {
		writeBroadcastError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, page)
}

func (h *Handler) broadcastProgress(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	campaignID, err := broadcastID(r)
	if err != nil {
		writeBroadcastError(w, r, err)
		return
	}
	var body struct {
		Sent     *int  `json:"sent"`
		Failed   *int  `json:"failed"`
		Finished *bool `json:"finished"`
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err = decode(r, &body); err != nil || body.Sent == nil || body.Failed == nil || body.Finished == nil {
		writeBroadcastError(w, r, broadcasts.ErrValidation)
		return
	}
	if err = h.broadcasts.Progress(r.Context(), companyID, campaignID, *body.Sent, *body.Failed, *body.Finished); err != nil {
		writeBroadcastError(w, r, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

func writeBroadcastError(w http.ResponseWriter, r *http.Request, err error) {
	switch {
	case errors.Is(err, broadcasts.ErrNotFound):
		httpjson.Error(w, http.StatusNotFound, "CAMPAIGN_NOT_FOUND", "Campaign not found", httpjson.RequestID(r.Context()), nil)
	case errors.Is(err, broadcasts.ErrValidation):
		httpjson.Error(w, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "Request validation failed", httpjson.RequestID(r.Context()), nil)
	default:
		httpjson.Error(w, http.StatusServiceUnavailable, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable", httpjson.RequestID(r.Context()), nil)
	}
}
