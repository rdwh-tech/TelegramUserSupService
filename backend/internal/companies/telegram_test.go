package companies

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"testing"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (fn roundTripFunc) RoundTrip(req *http.Request) (*http.Response, error) { return fn(req) }

func TestTelegramVerifierValidatesGetMeWithoutLeakingToken(t *testing.T) {
	const token = "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	var logs strings.Builder
	client := &http.Client{Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
		if req.URL.Path != "/bot"+token+"/getMe" {
			t.Fatalf("request path=%s", req.URL.Path)
		}
		return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader(`{"ok":true,"result":{"is_bot":true,"username":"help_bot"}}`)), Header: make(http.Header)}, nil
	})}
	verifier, err := NewTelegramVerifier(client, "https://api.telegram.org", slog.New(slog.NewTextHandler(&logs, nil)))
	if err != nil {
		t.Fatal(err)
	}
	username, err := verifier.Verify(context.Background(), token)
	if err != nil || username != "help_bot" {
		t.Fatalf("username=%q error=%v", username, err)
	}
	if strings.Contains(logs.String(), token) {
		t.Fatal("verification log contains token")
	}
}

func TestTelegramVerifierRejectsInvalidAndUnavailable(t *testing.T) {
	client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: http.StatusUnauthorized, Body: io.NopCloser(strings.NewReader(`{"ok":false}`))}, nil
	})}
	verifier, err := NewTelegramVerifier(client, "https://api.telegram.org", nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := verifier.Verify(context.Background(), "123456789:ABCDEFGHIJKLMNOPQRSTUV"); !errors.Is(err, ErrTokenInvalid) {
		t.Fatalf("invalid token error=%v", err)
	}
	client.Transport = roundTripFunc(func(*http.Request) (*http.Response, error) { return nil, errors.New("network failure") })
	if _, err := verifier.Verify(context.Background(), "123456789:ABCDEFGHIJKLMNOPQRSTUV"); err == nil || strings.Contains(err.Error(), "123456789") {
		t.Fatalf("network error=%v", err)
	}
}
