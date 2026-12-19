package web

import (
	"errors"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
	"net/http"
)

func writeRichError(w http.ResponseWriter, r *http.Request, err error) bool {
	var problem *richtext.Problem
	if errors.Is(err, richtext.ErrInvalid) {
		problem = &richtext.Problem{Code: "VALIDATION_ERROR"}
	} else if !errors.As(err, &problem) {
		return false
	}
	var details any
	if problem.Limit > 0 {
		details = map[string]int{"limit": problem.Limit, "actual": problem.Actual}
	}
	httpjson.Error(w, 422, problem.Code, "Invalid formatted text", requestID(r), details)
	return true
}
