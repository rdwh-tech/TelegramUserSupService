package web

import (
	"context"
	"net/http"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/staff"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type StaffManagementService interface {
	List(context.Context, auth.Principal) ([]staff.Member, error)
	Get(context.Context, auth.Principal, uuid.UUID) (staff.Member, error)
	SetRole(context.Context, auth.Principal, uuid.UUID, auth.Role) (staff.Member, error)
	SetBlocked(context.Context, auth.Principal, uuid.UUID, bool) (staff.Member, error)
	Exclude(context.Context, auth.Principal, uuid.UUID) error
}

func (h *Handler) staffManagementRoutes(r chi.Router) {
	r.Get("/api/company/staff", h.listStaff)
	r.Post("/api/company/staff/invite", h.inviteCompanyStaff)
	r.Get("/api/company/staff/{staffId}", h.getStaff)
	r.Patch("/api/company/staff/{staffId}/role", h.setStaffRole)
	r.Post("/api/company/staff/{staffId}/block", h.blockStaff)
	r.Delete("/api/company/staff/{staffId}/block", h.unblockStaff)
	r.Delete("/api/company/staff/{staffId}", h.excludeStaff)
}
func (h *Handler) inviteCompanyStaff(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Code string               `json:"code"`
		Role staff.InvitationRole `json:"role"`
	}
	if err := decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	if _, _, err := h.staff.CreateInvitation(r.Context(), principal(r), in.Code, in.Role); err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, map[string]bool{"success": true})
}
func staffID(r *http.Request) (uuid.UUID, error) {
	id, err := uuid.Parse(chi.URLParam(r, "staffId"))
	if err != nil || id == uuid.Nil {
		return uuid.Nil, auth.ErrValidation
	}
	return id, nil
}
func memberDTO(value staff.Member) map[string]any {
	return map[string]any{"id": value.ID, "login": value.Login, "fullName": value.FullName, "role": value.Role,
		"activeTicketId": value.ActiveTicketID, "activeTicketNumber": value.ActiveTicketNumber,
		"isBlocked": value.IsBlocked, "createdAt": value.CreatedAt}
}
func (h *Handler) listStaff(w http.ResponseWriter, r *http.Request) {
	items, err := h.management.List(r.Context(), principal(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	out := make([]any, 0, len(items))
	for _, item := range items {
		out = append(out, memberDTO(item))
	}
	httpjson.Write(w, http.StatusOK, out)
}
func (h *Handler) getStaff(w http.ResponseWriter, r *http.Request) {
	id, err := staffID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	member, err := h.management.Get(r.Context(), principal(r), id)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, memberDTO(member))
}
func (h *Handler) setStaffRole(w http.ResponseWriter, r *http.Request) {
	id, err := staffID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	var in struct {
		Role auth.Role `json:"role"`
	}
	if err = decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	member, err := h.management.SetRole(r.Context(), principal(r), id, in.Role)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, memberDTO(member))
}
func (h *Handler) blockStaff(w http.ResponseWriter, r *http.Request) { h.setStaffBlocked(w, r, true) }
func (h *Handler) unblockStaff(w http.ResponseWriter, r *http.Request) {
	h.setStaffBlocked(w, r, false)
}
func (h *Handler) setStaffBlocked(w http.ResponseWriter, r *http.Request, blocked bool) {
	id, err := staffID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	member, err := h.management.SetBlocked(r.Context(), principal(r), id, blocked)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, memberDTO(member))
}
func (h *Handler) excludeStaff(w http.ResponseWriter, r *http.Request) {
	id, err := staffID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	if err = h.management.Exclude(r.Context(), principal(r), id); err != nil {
		writeError(w, r, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}
