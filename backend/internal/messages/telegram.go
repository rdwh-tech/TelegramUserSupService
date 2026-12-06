package messages

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"

	"github.com/google/uuid"
)

type BotTokenProvider interface {
	BotToken(context.Context, uuid.UUID) (string, error)
}
type ClientFileSource interface {
	Download(context.Context, uuid.UUID, string) ([]byte, error)
}

type TelegramFileSource struct {
	tokens  BotTokenProvider
	client  *http.Client
	baseURL string
}

func NewTelegramFileSource(tokens BotTokenProvider, client *http.Client, baseURL string) (*TelegramFileSource, error) {
	if tokens == nil || client == nil {
		return nil, ErrValidation
	}
	parsed, err := url.Parse(baseURL)
	if err != nil || parsed.Scheme != "https" && parsed.Scheme != "http" || parsed.Host == "" {
		return nil, ErrValidation
	}
	copyClient := *client
	copyClient.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	return &TelegramFileSource{tokens: tokens, client: &copyClient, baseURL: strings.TrimRight(baseURL, "/")}, nil
}

func (s *TelegramFileSource) Download(ctx context.Context, companyID uuid.UUID, fileID string) ([]byte, error) {
	if companyID == uuid.Nil || fileID == "" || len(fileID) > 255 {
		return nil, ErrValidation
	}
	token, err := s.tokens.BotToken(ctx, companyID)
	if err != nil {
		return nil, errors.New("telegram file unavailable")
	}
	endpoint := s.baseURL + "/bot" + url.PathEscape(token) + "/getFile?file_id=" + url.QueryEscape(fileID)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, errors.New("telegram file unavailable")
	}
	resp, err := s.client.Do(req)
	if err != nil {
		return nil, errors.New("telegram file unavailable")
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return nil, errors.New("telegram file unavailable")
	}
	var metadata struct {
		OK     bool `json:"ok"`
		Result struct {
			FilePath string `json:"file_path"`
			FileSize int64  `json:"file_size"`
		} `json:"result"`
	}
	if err = json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&metadata); err != nil || !metadata.OK || metadata.Result.FilePath == "" || metadata.Result.FileSize > 20<<20 {
		return nil, errors.New("telegram file unavailable")
	}
	parts := strings.Split(metadata.Result.FilePath, "/")
	for i, part := range parts {
		if part == "" || part == "." || part == ".." {
			return nil, ErrValidation
		}
		parts[i] = url.PathEscape(part)
	}
	fileURL := fmt.Sprintf("%s/file/bot%s/%s", s.baseURL, url.PathEscape(token), strings.Join(parts, "/"))
	fileReq, err := http.NewRequestWithContext(ctx, http.MethodGet, fileURL, nil)
	if err != nil {
		return nil, errors.New("telegram file unavailable")
	}
	fileResp, err := s.client.Do(fileReq)
	if err != nil {
		return nil, errors.New("telegram file unavailable")
	}
	defer func() { _ = fileResp.Body.Close() }()
	if fileResp.StatusCode != http.StatusOK || fileResp.ContentLength > 20<<20 {
		return nil, errors.New("telegram file unavailable")
	}
	data, err := io.ReadAll(io.LimitReader(fileResp.Body, (20<<20)+1))
	if err != nil || len(data) == 0 || len(data) > 20<<20 {
		return nil, errors.New("telegram file unavailable")
	}
	return data, nil
}
