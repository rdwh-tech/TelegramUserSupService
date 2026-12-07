package messages

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/google/uuid"
)

type tokenStub string

func (t tokenStub) BotToken(context.Context, uuid.UUID) (string, error) { return string(t), nil }

func TestTelegramFileSourceDownloadsWithinLimitWithoutLeakingToken(t *testing.T) {
	secret := "123:secret"
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/getFile"):
			_, _ = fmt.Fprint(w, `{"ok":true,"result":{"file_path":"documents/report.pdf","file_size":9}}`)
		case strings.HasSuffix(r.URL.Path, "/documents/report.pdf"):
			_, _ = fmt.Fprint(w, "123456789")
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()
	source, err := NewTelegramFileSource(tokenStub(secret), server.Client(), server.URL)
	if err != nil {
		t.Fatal(err)
	}
	data, err := source.Download(context.Background(), uuid.New(), "file-id")
	if err != nil || string(data) != "123456789" {
		t.Fatalf("download: %q %v", data, err)
	}
	bad := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { http.Error(w, "invalid", http.StatusBadGateway) }))
	defer bad.Close()
	source, err = NewTelegramFileSource(tokenStub(secret), bad.Client(), bad.URL)
	if err != nil {
		t.Fatal(err)
	}
	_, err = source.Download(context.Background(), uuid.New(), "file-id")
	if err == nil || strings.Contains(err.Error(), secret) {
		t.Fatalf("secret leaked in error: %v", err)
	}
}
