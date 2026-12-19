package web

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/broadcasts"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type BroadcastService interface {
	Create(context.Context, auth.Principal, uuid.UUID, string, string) (broadcasts.Campaign, bool, error)
	Get(context.Context, auth.Principal, uuid.UUID) (broadcasts.Campaign, error)
}

type campaignResponse struct {
	Entities        json.RawMessage `json:"entities"`
	ID              uuid.UUID       `json:"id"`
	CompanyID       uuid.UUID       `json:"companyId"`
	MessageText     string          `json:"messageText"`
	Status          string          `json:"status"`
	TotalRecipients int             `json:"totalRecipients"`
	SentCount       int             `json:"sentCount"`
	FailedCount     int             `json:"failedCount"`
	StartedAt       time.Time       `json:"startedAt"`
	CompletedAt     *time.Time      `json:"completedAt"`
	CreatedAt       time.Time       `json:"createdAt"`
}

func campaignDTO(c broadcasts.Campaign) campaignResponse {
	return campaignResponse{ID: c.ID, CompanyID: c.CompanyID, MessageText: c.MessageText, Entities: c.Entities,
		Status: c.Status, TotalRecipients: c.TotalRecipients, SentCount: c.SentCount, FailedCount: c.FailedCount,
		StartedAt: c.StartedAt, CompletedAt: c.CompletedAt, CreatedAt: c.CreatedAt}
}

func (h *Handler) broadcastRoutes(r chi.Router) {
	r.Post("/api/broadcasts", h.createBroadcast)
	r.Get("/api/broadcasts/{campaignId}", h.getBroadcast)
}

func (h *Handler) createBroadcast(w http.ResponseWriter, r *http.Request) {
	key, err := uuid.Parse(r.Header.Get("Idempotency-Key"))
	if err != nil || key == uuid.Nil {
		writeBroadcastError(w, r, broadcasts.ErrValidation)
		return
	}
	var body struct {
		MessageText string `json:"messageText"`
		Format      string `json:"format"`
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err = decode(r, &body); err != nil {
		writeBroadcastError(w, r, broadcasts.ErrValidation)
		return
	}
	campaign, created, err := h.broadcasts.Create(r.Context(), principal(r), key, body.MessageText, body.Format)
	if err != nil {
		writeBroadcastError(w, r, err)
		return
	}
	status := http.StatusOK
	if created {
		status = http.StatusCreated
	}
	httpjson.Write(w, status, campaignDTO(campaign))
}

func (h *Handler) getBroadcast(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "campaignId"))
	if err != nil || id == uuid.Nil {
		writeBroadcastError(w, r, broadcasts.ErrValidation)
		return
	}
	campaign, err := h.broadcasts.Get(r.Context(), principal(r), id)
	if err != nil {
		writeBroadcastError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, campaignDTO(campaign))
}

func writeBroadcastError(w http.ResponseWriter, r *http.Request, err error) {
	if writeRichError(w, r, err) {
		return
	}
	switch {
	case errors.Is(err, broadcasts.ErrForbidden):
		httpjson.Error(w, http.StatusForbidden, "ACCESS_DENIED", "Access denied", requestID(r), nil)
	case errors.Is(err, broadcasts.ErrNotFound):
		httpjson.Error(w, http.StatusNotFound, "NOT_FOUND", "Campaign not found", requestID(r), nil)
	case errors.Is(err, broadcasts.ErrConflict):
		httpjson.Error(w, http.StatusConflict, "IDEMPOTENCY_CONFLICT", "Idempotency key already used", requestID(r), nil)
	case errors.Is(err, broadcasts.ErrValidation):
		httpjson.Error(w, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "Request validation failed", requestID(r), nil)
	default:
		httpjson.Error(w, http.StatusServiceUnavailable, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable", requestID(r), nil)
	}
}
