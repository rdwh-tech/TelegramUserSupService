package bot

import (
	"context"
	"errors"
	"io"
	"mime"
	"net/http"
	"strconv"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type MessageService interface {
	CreateClient(context.Context, uuid.UUID, uuid.UUID, messages.ClientInput) (messages.ClientResult, error)
	Rate(context.Context, uuid.UUID, uuid.UUID, int, *string) (messages.Rating, error)
	Delivery(context.Context, uuid.UUID, uuid.UUID, bool, *int64, *string) error
	OpenBotAttachment(context.Context, uuid.UUID, uuid.UUID) (messages.Attachment, io.ReadCloser, error)
}

func (h *Handler) messageRoutes(r chi.Router) {
	r.Post("/internal/bot/v1/tickets/{ticket_id}/messages", h.createMessage)
	r.Post("/internal/bot/v1/tickets/{ticket_id}/rating", h.rateTicket)
	r.Post("/internal/bot/v1/messages/{message_id}/delivery", h.recordDelivery)
	r.Get("/internal/bot/v1/attachments/{attachment_id}/file", h.downloadAttachment)
}

func (h *Handler) downloadAttachment(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	id, err := botUUID(r, "attachment_id")
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	a, file, err := h.messages.OpenBotAttachment(r.Context(), companyID, id)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	defer func() { _ = file.Close() }()
	w.Header().Set("Content-Type", a.MIMEType)
	w.Header().Set("Content-Length", strconv.FormatInt(a.FileSizeBytes, 10))
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": a.FileName}))
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if _, err = io.Copy(w, file); err != nil {
		h.log.Error("attachment stream failed", "request_id", httpjson.RequestID(r.Context()), "attachment_id", id, "error", err)
	}
}

func botUUID(r *http.Request, name string) (uuid.UUID, error) {
	id, err := uuid.Parse(chi.URLParam(r, name))
	if err != nil || id == uuid.Nil {
		return uuid.Nil, messages.ErrValidation
	}
	return id, nil
}

func (h *Handler) createMessage(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	ticketID, err := botUUID(r, "ticket_id")
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	var body messages.ClientInput
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err = decode(r, &body); err != nil {
		writeMessageError(w, r, messages.ErrValidation)
		return
	}
	result, err := h.messages.CreateClient(r.Context(), companyID, ticketID, body)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	status := http.StatusCreated
	if result.Duplicate {
		status = http.StatusOK
	}
	httpjson.Write(w, status, result)
}

func (h *Handler) rateTicket(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	ticketID, err := botUUID(r, "ticket_id")
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	var body struct {
		Score   int     `json:"score"`
		Comment *string `json:"comment"`
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err = decode(r, &body); err != nil {
		writeMessageError(w, r, messages.ErrValidation)
		return
	}
	result, err := h.messages.Rate(r.Context(), companyID, ticketID, body.Score, body.Comment)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusCreated, result)
}

func (h *Handler) recordDelivery(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	messageID, err := botUUID(r, "message_id")
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	var body struct {
		Delivered         bool    `json:"delivered"`
		TelegramMessageID *int64  `json:"telegram_message_id"`
		ErrorCode         *string `json:"error_code"`
		Error             *string `json:"error"`
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err = decode(r, &body); err != nil {
		writeMessageError(w, r, messages.ErrValidation)
		return
	}
	if err = h.messages.Delivery(r.Context(), companyID, messageID, body.Delivered, body.TelegramMessageID, body.ErrorCode); err != nil {
		writeMessageError(w, r, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

func writeMessageError(w http.ResponseWriter, r *http.Request, err error) {
	switch {
	case errors.Is(err, messages.ErrNotFound):
		httpjson.Error(w, http.StatusNotFound, "TICKET_NOT_FOUND", "Ticket not found", httpjson.RequestID(r.Context()), nil)
	case errors.Is(err, messages.ErrForbidden):
		httpjson.Error(w, http.StatusForbidden, "ACCESS_DENIED", "Access denied", httpjson.RequestID(r.Context()), nil)
	case errors.Is(err, messages.ErrClosed):
		httpjson.Error(w, http.StatusConflict, "TICKET_CLOSED", "Ticket is closed", httpjson.RequestID(r.Context()), nil)
	case errors.Is(err, messages.ErrNotClosed):
		httpjson.Error(w, http.StatusConflict, "TICKET_NOT_CLOSED", "Ticket is not closed", httpjson.RequestID(r.Context()), nil)
	case errors.Is(err, messages.ErrRatingExists):
		httpjson.Error(w, http.StatusConflict, "RATING_ALREADY_EXISTS", "Rating already exists", httpjson.RequestID(r.Context()), nil)
	case errors.Is(err, messages.ErrValidation), errors.Is(err, tickets.ErrValidation):
		httpjson.Error(w, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "Request validation failed", httpjson.RequestID(r.Context()), nil)
	default:
		httpjson.Error(w, http.StatusServiceUnavailable, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable", httpjson.RequestID(r.Context()), nil)
	}
}
