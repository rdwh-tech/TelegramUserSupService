package companies

import (
	"context"
	"testing"
	"time"

	"github.com/google/uuid"
)

type runtimeStub struct{ rows []BotSettings }

func (r *runtimeStub) ConnectedBots(context.Context) ([]BotSettings, error) { return r.rows, nil }

func TestRuntimeScopesAndExpiresBindings(t *testing.T) {
	ctx := context.Background()
	s, err := NewSettingsService(&settingsRepoStub{}, &verifierStub{}, "local-test", nil)
	if err != nil {
		t.Fatal(err)
	}
	repo := &runtimeStub{}
	runtime := NewBotRuntime(repo, s)
	empty, err := runtime.Bindings(ctx)
	if err != nil || len(empty) != 0 {
		t.Fatal("unexpected initial bindings")
	}
	id := uuid.New()
	token := "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	encrypted, err := s.encrypt(token)
	if err != nil {
		t.Fatal(err)
	}
	repo.rows = []BotSettings{{CompanyID: id, TokenCiphertext: encrypted}, {CompanyID: uuid.New(), TokenCiphertext: encrypted}, {CompanyID: uuid.New(), TokenCiphertext: []byte("broken")}}
	items, err := runtime.Bindings(ctx)
	if err != nil || len(items) != 1 || items[0].Token != token || items[0].CompanyID != id {
		t.Fatal("invalid binding selection")
	}
	key := items[0].ServiceToken
	again, err := runtime.Bindings(ctx)
	if err != nil || len(again) != 1 || again[0].ServiceToken != key || runtime.Lookup(key) != id || runtime.Lookup(token) != uuid.Nil {
		t.Fatal("invalid service token scope")
	}
	now := time.Now().Add(time.Minute)
	s.now = func() time.Time { return now }
	if runtime.Lookup(key) != uuid.Nil {
		t.Fatal("stale credential accepted")
	}
	items, err = runtime.Bindings(ctx)
	if err != nil || len(items) != 1 || items[0].ServiceToken == key {
		t.Fatal("expired credential reused")
	}
	repo.rows = nil
	if _, err = runtime.Bindings(ctx); err != nil || runtime.Lookup(items[0].ServiceToken) != uuid.Nil {
		t.Fatal("removed credential accepted")
	}
}
