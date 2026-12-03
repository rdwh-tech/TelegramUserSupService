package companies

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"time"

	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type TelegramVerifier struct {
	client  *http.Client
	baseURL string
	logger  *slog.Logger
}

func NewTelegramVerifier(client *http.Client, baseURL string, logger *slog.Logger) (*TelegramVerifier, error) {
	if client == nil || !strings.HasPrefix(baseURL, "https://") && !strings.HasPrefix(baseURL, "http://") {
		return nil, ErrSettingsValidation
	}
	if logger == nil {
		logger = slog.Default()
	}
	return &TelegramVerifier{client: client, baseURL: strings.TrimRight(baseURL, "/"), logger: logger.With("layer", "external", "component", "telegram")}, nil
}

func (v *TelegramVerifier) Verify(ctx context.Context, token string) (string, error) {
	started := time.Now()
	// Token characters are validated by the service before this method is called.
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, v.baseURL+"/bot"+token+"/getMe", nil)
	if err != nil {
		return "", ErrTokenInvalid
	}
	resp, err := v.client.Do(req)
	if err != nil {
		v.logger.Warn("Telegram verification failed", "request_id", requestctx.RequestID(ctx), "target", "Telegram getMe", "duration", time.Since(started))
		return "", errors.New("telegram verification unavailable")
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusNotFound {
		v.logger.Info("Telegram token rejected", "request_id", requestctx.RequestID(ctx), "target", "Telegram getMe", "duration", time.Since(started))
		return "", ErrTokenInvalid
	}
	if resp.StatusCode != http.StatusOK {
		return "", errors.New("telegram verification unavailable")
	}
	var body struct {
		OK     bool `json:"ok"`
		Result struct {
			IsBot    bool   `json:"is_bot"`
			Username string `json:"username"`
		} `json:"result"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&body); err != nil {
		return "", errors.New("telegram verification unavailable")
	}
	if !body.OK || !body.Result.IsBot || body.Result.Username == "" {
		return "", ErrTokenInvalid
	}
	v.logger.Info("Telegram token verified", "request_id", requestctx.RequestID(ctx), "target", "Telegram getMe", "duration", time.Since(started))
	return body.Result.Username, nil
}
