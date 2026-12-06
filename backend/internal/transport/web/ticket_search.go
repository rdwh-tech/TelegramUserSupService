package web

import (
	"net/http"
	"strconv"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

func parseTicketSearch(r *http.Request) (tickets.SearchFilter, error) {
	query := r.URL.Query()
	filter := tickets.SearchFilter{Status: query.Get("status")}
	for _, entry := range []struct {
		key    string
		target **uuid.UUID
	}{
		{"ticketId", &filter.TicketID}, {"clientId", &filter.ClientID}, {"operatorId", &filter.OperatorID},
	} {
		if raw := query.Get(entry.key); raw != "" {
			id, err := uuid.Parse(raw)
			if err != nil || id == uuid.Nil {
				return tickets.SearchFilter{}, tickets.ErrValidation
			}
			*entry.target = &id
		}
	}
	for _, entry := range []struct {
		key    string
		target **time.Time
	}{
		{"createdFrom", &filter.CreatedFrom}, {"createdTo", &filter.CreatedTo},
	} {
		if raw := query.Get(entry.key); raw != "" {
			value, err := time.Parse(time.RFC3339, raw)
			if err != nil {
				return tickets.SearchFilter{}, tickets.ErrValidation
			}
			*entry.target = &value
		}
	}
	for _, entry := range []struct {
		key    string
		target *int
	}{{"limit", &filter.Limit}, {"offset", &filter.Offset}} {
		if raw := query.Get(entry.key); raw != "" {
			value, err := strconv.Atoi(raw)
			if err != nil {
				return tickets.SearchFilter{}, tickets.ErrValidation
			}
			*entry.target = value
		}
	}
	return filter, nil
}

func (h *Handler) searchTickets(w http.ResponseWriter, r *http.Request) {
	filter, err := parseTicketSearch(r)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	items, err := h.tickets.Search(r.Context(), principal(r), filter)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	writeTicketList(w, items)
}
func (h *Handler) archiveTickets(w http.ResponseWriter, r *http.Request) {
	filter, err := parseTicketSearch(r)
	if err != nil || filter.Status != "" && filter.Status != "closed" {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	items, err := h.tickets.Archive(r.Context(), principal(r), filter)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	writeTicketList(w, items)
}
func writeTicketList(w http.ResponseWriter, items []tickets.Ticket) {
	out := make([]any, 0, len(items))
	for _, item := range items {
		out = append(out, ticketDTO(item))
	}
	httpjson.Write(w, http.StatusOK, out)
}
func (h *Handler) ticketHistory(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil || id == uuid.Nil {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	changes, err := h.tickets.History(r.Context(), principal(r), id)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	out := make([]any, 0, len(changes))
	for _, change := range changes {
		var actor *uuid.UUID
		if change.UserID != uuid.Nil {
			actor = &change.UserID
		}
		var old *string
		if change.OldStatus != "" {
			old = &change.OldStatus
		}
		out = append(out, map[string]any{"id": change.ID, "ticketId": change.TicketID, "oldStatus": old,
			"newStatus": change.NewStatus, "changedByUserId": actor, "triggerType": change.Trigger, "comment": change.Comment, "createdAt": change.CreatedAt})
	}
	httpjson.Write(w, http.StatusOK, out)
}
