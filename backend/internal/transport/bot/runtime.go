package bot

import (
	"context"
	"net/http"

	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type BindingService interface {
	Bindings(context.Context) ([]companies.Binding, error)
}

// PrivateHandler is mounted exclusively on the Unix listener.
func PrivateHandler(service BindingService) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/bindings", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		rows, err := service.Bindings(r.Context())
		if err != nil {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		result := make([]map[string]string, 0, len(rows))
		for _, row := range rows {
			result = append(result, map[string]string{"company_id": row.CompanyID.String(), "bot_token": row.Token, "service_token": row.ServiceToken})
		}
		httpjson.Write(w, http.StatusOK, result)
	})
	return mux
}
