package bot

import (
	"context"
	"net/http"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type SettingsService interface {
	BotConfig(context.Context, uuid.UUID) (companies.BotPublicConfig, error)
	BotFAQs(context.Context, uuid.UUID) ([]companies.FAQ, error)
}

func (h *Handler) config(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	config, err := h.settings.BotConfig(r.Context(), companyID)
	if err != nil {
		writeError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusOK, map[string]any{
		"company_id": config.CompanyID, "company_name": config.CompanyName, "is_company_active": config.IsCompanyActive,
		"welcome_message": config.WelcomeMessage, "welcome_entities": config.Entities, "updated_at": config.UpdatedAt,
		"attachment_limits": map[string]any{"max_file_size_bytes": config.AttachmentLimits.MaxFileSizeBytes,
			"photo_mime_types":    config.AttachmentLimits.PhotoMIMETypes,
			"document_extensions": config.AttachmentLimits.DocumentExtensions},
	})
}

func (h *Handler) faq(w http.ResponseWriter, r *http.Request) {
	companyID, ok := h.authenticate(w, r)
	if !ok {
		return
	}
	items, err := h.settings.BotFAQs(r.Context(), companyID)
	if err != nil {
		writeError(w, r, err)
		return
	}
	out := make([]any, 0, len(items))
	for _, item := range items {
		out = append(out, map[string]any{"id": item.ID, "question": item.Question, "answer": item.Answer, "entities": item.Entities, "sort_order": item.SortOrder})
	}
	httpjson.Write(w, http.StatusOK, map[string]any{"items": out})
}
