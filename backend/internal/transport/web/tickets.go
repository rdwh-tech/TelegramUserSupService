package web

import (
	"context"
	"errors"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"net/http"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type TicketService interface {
	ListQueue(context.Context, auth.Principal, string) ([]tickets.Ticket, error)
	MyActive(context.Context, auth.Principal) (*tickets.Ticket, error)
	Get(context.Context, auth.Principal, uuid.UUID) (tickets.Ticket, error)
	Assign(context.Context, auth.Principal, uuid.UUID) (tickets.Ticket, error)
	Escalate(context.Context, auth.Principal, uuid.UUID, *string) (tickets.Ticket, error)
	Close(context.Context, auth.Principal, uuid.UUID, *string) (tickets.Ticket, error)
	Search(context.Context, auth.Principal, tickets.SearchFilter) ([]tickets.Ticket, error)
	Archive(context.Context, auth.Principal, tickets.SearchFilter) ([]tickets.Ticket, error)
	History(context.Context, auth.Principal, uuid.UUID) ([]tickets.StatusChange, error)
	WaitForClient(context.Context, auth.Principal, uuid.UUID) (tickets.Ticket, error)
}

func (h *Handler) ticketRoutes(r chi.Router) {
	r.Get("/api/tickets/queue/l1", h.queue("l1"))
	r.Get("/api/tickets/queue/l2", h.queue("l2"))
	r.Get("/api/tickets/my-active", h.myActive)
	r.Get("/api/tickets/archive", h.archiveTickets)
	r.Get("/api/tickets/search", h.searchTickets)
	r.Get("/api/tickets/{ticketId}", h.getTicket)
	r.Get("/api/tickets/{ticketId}/history", h.ticketHistory)
	r.Post("/api/tickets/{ticketId}/assign", h.assignTicket)
	r.Post("/api/tickets/{ticketId}/escalate", h.escalateTicket)
	r.Post("/api/tickets/{ticketId}/wait-client", h.waitForClient)
	r.Post("/api/tickets/{ticketId}/close", h.closeTicket)
}

func (h *Handler) queue(line string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		items, err := h.tickets.ListQueue(r.Context(), principal(r), line)
		if err != nil {
			writeTicketError(w, r, err)
			return
		}
		out := make([]any, 0, len(items))
		for _, item := range items {
			out = append(out, ticketDTO(item))
		}
		httpjson.Write(w, http.StatusOK, out)
	}
}

func (h *Handler) myActive(w http.ResponseWriter, r *http.Request) {
	item, err := h.tickets.MyActive(r.Context(), principal(r))
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	if item == nil {
		httpjson.Write(w, http.StatusOK, nil)
		return
	}
	httpjson.Write(w, http.StatusOK, ticketDTO(*item))
}

func (h *Handler) getTicket(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	item, err := h.tickets.Get(r.Context(), principal(r), id)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, ticketDTO(item))
}

func (h *Handler) assignTicket(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	item, err := h.tickets.Assign(r.Context(), principal(r), id)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, ticketDTO(item))
}

func (h *Handler) escalateTicket(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	var in struct {
		Reason *string `json:"reason"`
	}
	if r.ContentLength != 0 {
		if err := decode(r, &in); err != nil {
			writeTicketError(w, r, err)
			return
		}
	}
	item, err := h.tickets.Escalate(r.Context(), principal(r), id, in.Reason)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, ticketDTO(item))
}

func (h *Handler) closeTicket(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	var in struct {
		ResolutionNotes *string `json:"resolutionNotes"`
	}
	if r.ContentLength != 0 {
		if err := decode(r, &in); err != nil {
			writeTicketError(w, r, err)
			return
		}
	}
	item, err := h.tickets.Close(r.Context(), principal(r), id, in.ResolutionNotes)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, ticketDTO(item))
}

func writeTicketError(w http.ResponseWriter, r *http.Request, err error) {
	switch {
	case errors.Is(err, tickets.ErrAccessDenied):
		httpjson.Error(w, http.StatusForbidden, "ACCESS_DENIED", "Access denied", requestID(r), nil)
	case errors.Is(err, tickets.ErrNotFound):
		httpjson.Error(w, http.StatusNotFound, "NOT_FOUND", "Ticket not found", requestID(r), nil)
	case errors.Is(err, tickets.ErrValidation), errors.Is(err, auth.ErrValidation):
		httpjson.Error(w, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "Request validation failed", requestID(r), nil)
	case errors.Is(err, dispatch.Auto):
		dispatchReply(w, r, nil, err)
	case errors.Is(err, tickets.ErrAlreadyTaken):
		httpjson.Error(w, http.StatusConflict, "TICKET_ALREADY_TAKEN", "Ticket is already taken", requestID(r), nil)
	case errors.Is(err, tickets.ErrActiveExists):
		httpjson.Error(w, http.StatusConflict, "ACTIVE_TICKET_EXISTS", "Operator already has an active ticket", requestID(r), nil)
	case errors.Is(err, tickets.ErrTransitionForbidden):
		httpjson.Error(w, http.StatusConflict, "STATUS_TRANSITION_FORBIDDEN", "Status transition is forbidden", requestID(r), nil)
	default:
		httpjson.Error(w, http.StatusServiceUnavailable, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable", requestID(r), nil)
	}
}

func ticketDTO(t tickets.Ticket) map[string]any {
	fullName := ""
	if t.Client.FullName != nil {
		fullName = *t.Client.FullName
	}
	return map[string]any{
		"assignmentId": t.AssignmentID, "queuedAt": t.QueuedAt, "reserved": t.Reserved, "id": t.ID, "ticketNumber": t.TicketNumber, "companyId": t.CompanyID, "clientId": t.ClientID,
		"client": map[string]any{"id": t.Client.ID, "companyId": t.Client.CompanyID, "telegramUserId": t.Client.TelegramUserID,
			"telegramChatId": t.Client.TelegramChatID, "username": t.Client.Username, "fullName": fullName, "createdAt": t.Client.CreatedAt},
		"assignedOperatorId": t.AssignedOperatorID, "lastOperatorId": t.LastOperatorID, "slaPolicyId": t.SLAPolicyID, "status": t.Status,
		"escalationLevel": t.EscalationLevel, "firstMessagePreview": t.FirstMessagePreview,
		"escalationReason": t.EscalationReason, "escalatedByUserId": t.EscalatedByUserID,
		"escalatedAt": t.EscalatedAt, "firstResponseAt": t.FirstResponseAt, "closedAt": t.ClosedAt,
		"createdAt": t.CreatedAt, "updatedAt": t.UpdatedAt,
		"slaStatus": t.SLAStatus, "ratingScore": t.RatingScore,
	}
}
