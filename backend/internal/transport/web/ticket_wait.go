package web

import (
	"net/http"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

func (h *Handler) waitForClient(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil || id == uuid.Nil {
		writeTicketError(w, r, tickets.ErrValidation)
		return
	}
	result, err := h.tickets.WaitForClient(r.Context(), principal(r), id)
	if err != nil {
		writeTicketError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, ticketDTO(result))
}
