package web

import (
	"context"
	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
	"net/http"
)

type TemplateService interface {
	List(context.Context, auth.Principal, string, string, bool) ([]companies.Template, error)
	Create(context.Context, auth.Principal, uuid.UUID, companies.Template) (companies.Template, error)
	Replace(context.Context, auth.Principal, companies.Template) (companies.Template, error)
	Render(context.Context, auth.Principal, uuid.UUID, uuid.UUID, int) (companies.Draft, error)
}

func (h *Handler) SetTemplateService(s TemplateService) { h.templates = s }
func (h *Handler) templateRoutes(r chi.Router) {
	const path = "/api/company/reply-templates"
	r.Get(path, h.listTemplates)
	r.Post(path, h.createTemplate)
	r.Put(path+"/{templateId}", h.replaceTemplate)
	r.Post("/api/tickets/{ticketId}/reply-templates/{templateId}/render", h.renderTemplate)
	r.Post("/api/format/preview", preview)
}

type templateInput struct{ Title, Category, Source string }

func (i templateInput) value() companies.Template {
	return companies.Template{Title: i.Title, Category: i.Category, Source: i.Source}
}
func respondTemplate(w http.ResponseWriter, r *http.Request, status int, out any, e error) {
	if e != nil {
		writeError(w, r, e)
		return
	}
	httpjson.Write(w, status, out)
}
func (h *Handler) listTemplates(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	a := q.Get("archived")
	if a != "" && a != "false" && a != "true" {
		writeError(w, r, auth.ErrValidation)
		return
	}
	out, e := h.templates.List(r.Context(), principal(r), q.Get("q"), q.Get("category"), a == "true")
	respondTemplate(w, r, 200, out, e)
}
func (h *Handler) createTemplate(w http.ResponseWriter, r *http.Request) {
	var in templateInput
	key, e := uuid.Parse(r.Header.Get("Idempotency-Key"))
	if e != nil || decode(r, &in) != nil {
		writeError(w, r, auth.ErrValidation)
		return
	}
	out, e := h.templates.Create(r.Context(), principal(r), key, in.value())
	respondTemplate(w, r, 201, out, e)
}
func (h *Handler) replaceTemplate(w http.ResponseWriter, r *http.Request) {
	var in struct {
		templateInput
		Version  int
		Archived *bool
	}
	id, e := uuid.Parse(chi.URLParam(r, "templateId"))
	if e != nil || decode(r, &in) != nil || in.Archived == nil {
		writeError(w, r, auth.ErrValidation)
		return
	}
	t := in.value()
	t.ID = id
	t.Version = in.Version
	t.Archived = *in.Archived
	out, e := h.templates.Replace(r.Context(), principal(r), t)
	respondTemplate(w, r, 200, out, e)
}
func (h *Handler) renderTemplate(w http.ResponseWriter, r *http.Request) {
	var in struct{ Version int }
	ticket, err := messageID(r)
	id, e := uuid.Parse(chi.URLParam(r, "templateId"))
	if err != nil || e != nil || decode(r, &in) != nil {
		writeError(w, r, auth.ErrValidation)
		return
	}
	out, e := h.templates.Render(r.Context(), principal(r), ticket, id, in.Version)
	respondTemplate(w, r, 200, out, e)
}
func preview(w http.ResponseWriter, r *http.Request) {
	var in struct{ Source, Target string }
	if e := decode(r, &in); e != nil {
		writeError(w, r, e)
		return
	}
	out, e := companies.Preview(principal(r), in.Source, in.Target)
	respondTemplate(w, r, 200, out, e)
}
