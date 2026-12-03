package web

import (
	"net/http"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

func (h *Handler) getCompany(w http.ResponseWriter, r *http.Request) {
	value, err := h.settings.GetCompany(r.Context(), principal(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, companyDTO(value))
}
func (h *Handler) updateCompany(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Name        *string `json:"name"`
		Description *string `json:"description"`
	}
	if err := decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	value, err := h.settings.UpdateCompany(r.Context(), principal(r), companies.CompanyPatch{Name: in.Name, Description: in.Description})
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, companyDTO(value))
}
func scheduleDTO(days []companies.Schedule) []any {
	out := make([]any, 0, len(days))
	for _, day := range days {
		out = append(out, map[string]any{"id": day.ID, "companyId": day.CompanyID, "dayOfWeek": day.DayOfWeek,
			"isWorkingDay": day.IsWorkingDay, "startTime": day.StartTime, "endTime": day.EndTime, "timezone": day.Timezone})
	}
	return out
}
func (h *Handler) getSchedule(w http.ResponseWriter, r *http.Request) {
	days, err := h.settings.GetSchedule(r.Context(), principal(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, scheduleDTO(days))
}
func (h *Handler) updateSchedule(w http.ResponseWriter, r *http.Request) {
	var in []struct {
		ID           *uuid.UUID `json:"id"`
		CompanyID    *uuid.UUID `json:"companyId"`
		DayOfWeek    int        `json:"dayOfWeek"`
		IsWorkingDay bool       `json:"isWorkingDay"`
		StartTime    *string    `json:"startTime"`
		EndTime      *string    `json:"endTime"`
		Timezone     *string    `json:"timezone"`
	}
	if err := decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	patches := make([]companies.SchedulePatch, 0, len(in))
	for _, day := range in {
		patches = append(patches, companies.SchedulePatch{DayOfWeek: day.DayOfWeek, IsWorkingDay: day.IsWorkingDay, StartTime: day.StartTime, EndTime: day.EndTime})
	}
	days, err := h.settings.UpdateSchedule(r.Context(), principal(r), patches)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, scheduleDTO(days))
}
func slaDTO(value companies.SLA) map[string]any {
	return map[string]any{"id": value.ID, "companyId": value.CompanyID, "version": value.Version,
		"frtLimitMinutesL1": value.FRTL1, "ttrLimitMinutesL1": value.TTRL1, "artLimitMinutesL1": value.ARTL1,
		"frtLimitMinutesL2": value.FRTL2, "ttrLimitMinutesL2": value.TTRL2, "artLimitMinutesL2": value.ARTL2,
		"isActive": value.IsActive, "createdAt": value.CreatedAt}
}
func (h *Handler) getSLA(w http.ResponseWriter, r *http.Request) {
	value, err := h.settings.GetSLA(r.Context(), principal(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, slaDTO(value))
}
func (h *Handler) updateSLA(w http.ResponseWriter, r *http.Request) {
	var in struct {
		FRTL1 int  `json:"frtLimitMinutesL1"`
		TTRL1 int  `json:"ttrLimitMinutesL1"`
		FRTL2 *int `json:"frtLimitMinutesL2"`
		TTRL2 *int `json:"ttrLimitMinutesL2"`
	}
	if err := decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	value, err := h.settings.UpdateSLA(r.Context(), principal(r), companies.SLAPatch{FRTL1: in.FRTL1, TTRL1: in.TTRL1, FRTL2: in.FRTL2, TTRL2: in.TTRL2})
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, slaDTO(value))
}
