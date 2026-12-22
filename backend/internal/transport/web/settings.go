package web

import (
	"context"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
	"net/http"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type SettingsService interface {
	GetCompany(context.Context, auth.Principal) (companies.Company, error)
	UpdateCompany(context.Context, auth.Principal, companies.CompanyPatch) (companies.Company, error)
	GetSchedule(context.Context, auth.Principal) ([]companies.Schedule, error)
	UpdateSchedule(context.Context, auth.Principal, []companies.SchedulePatch) ([]companies.Schedule, error)
	GetSLA(context.Context, auth.Principal) (companies.SLA, error)
	UpdateSLA(context.Context, auth.Principal, companies.SLAPatch) (companies.SLA, error)
	GetBotSettings(context.Context, auth.Principal) (companies.BotSettings, error)
	UpdateBotSettings(context.Context, auth.Principal, companies.BotSettingsPatch) (companies.BotSettings, error)
	ListFAQs(context.Context, auth.Principal) ([]companies.FAQ, error)
	CreateFAQ(context.Context, auth.Principal, string, string, int, string) (companies.FAQ, error)
	UpdateFAQ(context.Context, auth.Principal, uuid.UUID, companies.FAQPatch) (companies.FAQ, error)
	DeleteFAQ(context.Context, auth.Principal, uuid.UUID) error
}

func (h *Handler) settingsRoutes(r chi.Router) {
	r.Get("/api/company", h.getCompany)
	r.Put("/api/company", h.updateCompany)
	r.Get("/api/company/schedule", h.getSchedule)
	r.Put("/api/company/schedule", h.updateSchedule)
	r.Get("/api/company/sla", h.getSLA)
	r.Put("/api/company/sla", h.updateSLA)
	r.Get("/api/company/bot", h.getBotSettings)
	r.Put("/api/company/bot", h.updateBotSettings)
	r.Get("/api/company/faqs", h.listFAQs)
	r.Post("/api/company/faqs", h.createFAQ)
	r.Put("/api/company/faqs/{faqId}", h.updateFAQ)
	r.Delete("/api/company/faqs/{faqId}", h.deleteFAQ)
}

func botSettingsDTO(v companies.BotSettings) map[string]any {
	source, format := richtext.Editable(v.WelcomeMessage, v.Source)
	masked := ""
	if v.TokenHash != "" {
		masked = "********"
	}
	return map[string]any{"id": v.ID, "companyId": v.CompanyID, "botToken": masked, "botUsername": v.Username,
		"welcomeMessage": v.WelcomeMessage, "entities": v.Entities, "format": format, "source": source, "isConnected": v.IsConnected, "createdAt": v.CreatedAt, "updatedAt": v.UpdatedAt}
}

func faqDTO(v companies.FAQ) map[string]any {
	source, format := richtext.Editable(v.Answer, v.Source)
	return map[string]any{"id": v.ID, "companyId": v.CompanyID, "question": v.Question, "answer": v.Answer, "entities": v.Entities, "format": format, "source": source,
		"sortOrder": v.SortOrder, "isActive": v.IsActive, "createdAt": v.CreatedAt, "updatedAt": v.UpdatedAt}
}

func (h *Handler) getBotSettings(w http.ResponseWriter, r *http.Request) {
	result, err := h.settings.GetBotSettings(r.Context(), principal(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, botSettingsDTO(result))
}

func (h *Handler) updateBotSettings(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Format         string  `json:"format"`
		ReplaceBot     bool    `json:"replaceBot"`
		BotToken       *string `json:"botToken"`
		WelcomeMessage *string `json:"welcomeMessage"`
	}
	if err := decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	result, err := h.settings.UpdateBotSettings(r.Context(), principal(r), companies.BotSettingsPatch{ReplaceBot: in.ReplaceBot, Format: in.Format, Token: in.BotToken, WelcomeMessage: in.WelcomeMessage})
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, botSettingsDTO(result))
}

func (h *Handler) listFAQs(w http.ResponseWriter, r *http.Request) {
	items, err := h.settings.ListFAQs(r.Context(), principal(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	out := make([]any, 0, len(items))
	for _, v := range items {
		out = append(out, faqDTO(v))
	}
	httpjson.Write(w, http.StatusOK, out)
}

func (h *Handler) createFAQ(w http.ResponseWriter, r *http.Request) {
	var in struct {
		Format    string `json:"format"`
		Question  string `json:"question"`
		Answer    string `json:"answer"`
		SortOrder int    `json:"sortOrder"`
	}
	if err := decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	result, err := h.settings.CreateFAQ(r.Context(), principal(r), in.Question, in.Answer, in.SortOrder, in.Format)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusCreated, faqDTO(result))
}

func faqID(r *http.Request) (uuid.UUID, error) {
	id, err := uuid.Parse(chi.URLParam(r, "faqId"))
	if err != nil || id == uuid.Nil {
		return uuid.Nil, companies.ErrSettingsValidation
	}
	return id, nil
}

func (h *Handler) updateFAQ(w http.ResponseWriter, r *http.Request) {
	id, err := faqID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	var in struct {
		Format    string  `json:"format"`
		Question  *string `json:"question"`
		Answer    *string `json:"answer"`
		SortOrder *int    `json:"sortOrder"`
		IsActive  *bool   `json:"isActive"`
	}
	if err = decode(r, &in); err != nil {
		writeError(w, r, err)
		return
	}
	result, err := h.settings.UpdateFAQ(r.Context(), principal(r), id, companies.FAQPatch{Format: in.Format, Question: in.Question, Answer: in.Answer, SortOrder: in.SortOrder, IsActive: in.IsActive})
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, faqDTO(result))
}

func (h *Handler) deleteFAQ(w http.ResponseWriter, r *http.Request) {
	id, err := faqID(r)
	if err != nil {
		writeError(w, r, err)
		return
	}
	if err = h.settings.DeleteFAQ(r.Context(), principal(r), id); err != nil {
		writeError(w, r, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}
