package bot

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"strconv"
	"strings"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type optionalName struct {
	Value *string
	Set   bool
}

func (n *optionalName) UnmarshalJSON(data []byte) error {
	n.Set = true
	return json.Unmarshal(data, &n.Value)
}

type TicketService interface {
	AuthenticateBot(context.Context, string) (uuid.UUID, error)
	UpsertBotClient(context.Context, uuid.UUID, tickets.ClientInput) (tickets.BotClientResult, error)
	GetBotClientContext(context.Context, uuid.UUID, int64) (tickets.BotClientContext, error)
	CreateBotTicket(context.Context, uuid.UUID, tickets.CreateInput) (tickets.BotTicketResult, error)
	ReopenBotTicket(context.Context, uuid.UUID, uuid.UUID) (tickets.BotTicketResult, error)
}

type Handler struct {
	service    TicketService
	messages   MessageService
	broadcasts BroadcastService
	settings   SettingsService
	log        *slog.Logger
}

func (h *Handler) SetMessageService(service MessageService)     { h.messages = service }
func (h *Handler) SetBroadcastService(service BroadcastService) { h.broadcasts = service }

func NewHandler(service TicketService, log *slog.Logger) *Handler {
	return NewHandlerWithSettings(service, nil, log)
}

func NewHandlerWithSettings(service TicketService, settings SettingsService, log *slog.Logger) *Handler {
	if service == nil {
		return nil
	}
	if log == nil {
		log = slog.Default()
	}
	return &Handler{service: service, settings: settings, log: log.With("layer", "handler", "component", "bot")}
}

func (h *Handler) Routes(r chi.Router) {
	r.Put("/internal/bot/v1/clients/{telegram_user_id}", h.upsertClient)
	r.Get("/internal/bot/v1/clients/{telegram_user_id}/context", h.clientContext)
	r.Post("/internal/bot/v1/tickets", h.create)
	r.Post("/internal/bot/v1/tickets/{ticket_id}/reopen", h.reopen)
	if h.messages != nil {
		h.messageRoutes(r)
	}
	if h.broadcasts != nil {
		h.broadcastRoutes(r)
	}
	if h.settings != nil {
		r.Get("/internal/bot/v1/config", h.config)
		r.Get("/internal/bot/v1/faq", h.faq)
	}
}

func telegramUserID(r *http.Request) (int64, error) {
	id, err := strconv.ParseInt(chi.URLParam(r, "telegram_user_id"), 10, 64)
	if err != nil || id <= 0 {
		return 0, tickets.ErrValidation
	}
	return id, nil
}

func (h *Handler) upsertClient(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	id, err := telegramUserID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	var body struct {
		TelegramChatID int64        `json:"telegram_chat_id"`
		Username       *string      `json:"username"`
		FullName       *string      `json:"full_name"`
		FirstName      optionalName `json:"first_name"`
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err := decode(r, &body); err != nil {
		writeError(w, r, tickets.ErrValidation)
		return
	}
	result, err := h.service.UpsertBotClient(r.Context(), companyID, tickets.ClientInput{
		TelegramUserID: id, TelegramChatID: body.TelegramChatID, Username: body.Username, FullName: body.FullName, FirstName: body.FirstName.Value, FirstNameSet: body.FirstName.Set})
	if err != nil {
		writeError(w, r, err)
		return
	}
	h.log.Info("bot client request handled", "request_id", httpjson.RequestID(r.Context()), "client_id", result.ClientID)
	httpjson.Write(w, http.StatusOK, result)
}

func (h *Handler) clientContext(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	id, err := telegramUserID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	result, err := h.service.GetBotClientContext(r.Context(), companyID, id)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, result)
}

func (h *Handler) authenticate(w http.ResponseWriter, r *http.Request) (uuid.UUID, bool) {
	header := r.Header.Get("Authorization")
	token, ok := strings.CutPrefix(header, "Bearer ")
	if !ok || token == "" {
		writeError(w, r, tickets.ErrInvalidServiceToken)
		return uuid.Nil, false
	}
	companyID, err := h.service.AuthenticateBot(r.Context(), token)
	if err != nil {
		writeError(w, r, err)
		return uuid.Nil, false
	}
	return companyID, true
}

func (h *Handler) create(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	key, err := uuid.Parse(r.Header.Get("Idempotency-Key"))
	if err != nil || key == uuid.Nil {
		writeError(w, r, tickets.ErrValidation)
		return
	}
	var body struct {
		TelegramUserID int64        `json:"telegram_user_id"`
		TelegramChatID int64        `json:"telegram_chat_id"`
		Username       *string      `json:"username"`
		FullName       *string      `json:"full_name"`
		FirstName      optionalName `json:"first_name"`
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	if err := decode(r, &body); err != nil {
		writeError(w, r, tickets.ErrValidation)
		return
	}
	result, err := h.service.CreateBotTicket(r.Context(), companyID, tickets.CreateInput{ClientInput: tickets.ClientInput{
		TelegramUserID: body.TelegramUserID, TelegramChatID: body.TelegramChatID, Username: body.Username,
		FullName: body.FullName, FirstName: body.FirstName.Value, FirstNameSet: body.FirstName.Set}, IdempotencyKey: key})
	if err != nil {
		writeError(w, r, err)
		return
	}
	h.log.Info("bot ticket request handled", "request_id", httpjson.RequestID(r.Context()), "ticket_id", result.TicketID)
	httpjson.Write(w, http.StatusCreated, result)
}

func (h *Handler) reopen(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	ticketID, err := uuid.Parse(chi.URLParam(r, "ticket_id"))
	if err != nil || ticketID == uuid.Nil {
		writeError(w, r, tickets.ErrValidation)
		return
	}
	result, err := h.service.ReopenBotTicket(r.Context(), companyID, ticketID)
	if err != nil {
		writeError(w, r, err)
		return
	}
	h.log.Info("bot reopen request handled", "request_id", httpjson.RequestID(r.Context()), "ticket_id", ticketID)
	httpjson.Write(w, http.StatusOK, result)
}

func decode(r *http.Request, dst any) error {
	dec := json.NewDecoder(r.Body)
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		return err
	}
	var extra any
	if err := dec.Decode(&extra); err != io.EOF {
		return tickets.ErrValidation
	}
	return nil
}

func writeError(w http.ResponseWriter, r *http.Request, err error) {
	status, code, message := http.StatusServiceUnavailable, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable"
	var details any
	switch {
	case errors.Is(err, tickets.ErrInvalidServiceToken):
		status, code, message = http.StatusUnauthorized, "INVALID_SERVICE_TOKEN", "Invalid service token"
	case errors.Is(err, tickets.ErrAccessDenied):
		status, code, message = http.StatusForbidden, "ACCESS_DENIED", "Access denied"
	case errors.Is(err, tickets.ErrCompanyInactive):
		status, code, message = http.StatusForbidden, "COMPANY_INACTIVE", "Company is inactive"
	case errors.Is(err, tickets.ErrValidation):
		status, code, message = http.StatusUnprocessableEntity, "VALIDATION_ERROR", "Request validation failed"
	case errors.Is(err, companies.ErrSettingsNotFound):
		status, code, message = http.StatusForbidden, "ACCESS_DENIED", "Access denied"
	case errors.Is(err, tickets.ErrClientActive):
		status, code, message = http.StatusConflict, "CLIENT_ACTIVE_TICKET_EXISTS", "Client already has an active ticket"
		var active *tickets.ClientActiveError
		if errors.As(err, &active) {
			details = map[string]any{"ticket_id": active.TicketID, "ticket_number": active.TicketNumber, "status": active.Status}
		}
	case errors.Is(err, tickets.ErrReopenNotAllowed):
		status, code, message = http.StatusConflict, "REOPEN_NOT_ALLOWED", "Ticket cannot be reopened"
	case errors.Is(err, tickets.ErrNotFound):
		status, code, message = http.StatusForbidden, "ACCESS_DENIED", "Access denied"
	}
	httpjson.Error(w, status, code, message, httpjson.RequestID(r.Context()), details)
}
