package companies

import (
	"context"
	"crypto/rand"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"
)

type Binding struct {
	CompanyID           uuid.UUID
	Token, ServiceToken string
}

type BindingRepository interface {
	ConnectedBots(context.Context) ([]BotSettings, error)
}

// BotRuntime grants short-lived API credentials only to workers with access
// to the private socket. Legacy service tokens keep their normal DB lifecycle.
type BotRuntime struct {
	repo         BindingRepository
	settings     *SettingsService
	mu           sync.RWMutex
	expires      time.Time
	fingerprints map[uuid.UUID]string
	keys         map[uuid.UUID]string
	owners       map[string]uuid.UUID
}

func NewBotRuntime(repo BindingRepository, settings *SettingsService) *BotRuntime {
	return &BotRuntime{repo: repo, settings: settings}
}

func (r *BotRuntime) Lookup(key string) uuid.UUID {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if !r.settings.now().Before(r.expires) {
		return uuid.Nil
	}
	return r.owners[key]
}

func (r *BotRuntime) Bindings(ctx context.Context) ([]Binding, error) {
	rows, err := r.repo.ConnectedBots(ctx)
	if err != nil {
		return nil, err
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	now := r.settings.now()
	fingerprints := make(map[uuid.UUID]string)
	keys := make(map[uuid.UUID]string)
	owners := make(map[string]uuid.UUID)
	seen := make(map[string]bool)
	result := make([]Binding, 0, len(rows))
	for _, row := range rows {
		token, err := r.settings.decrypt(row.TokenCiphertext)
		if err != nil || !validBotToken(token) {
			r.settings.logger.Error("invalid stored Telegram credential", "company_id", row.CompanyID)
			continue
		}
		botID, _, _ := strings.Cut(token, ":")
		if seen[botID] {
			r.settings.logger.Warn("duplicate Telegram binding ignored", "company_id", row.CompanyID)
			continue
		}
		seen[botID] = true
		key := r.keys[row.CompanyID]
		fingerprints[row.CompanyID] = row.TokenHash
		if r.fingerprints[row.CompanyID] != row.TokenHash || key == "" || !now.Before(r.expires) {
			key = rand.Text() + rand.Text()
		}
		keys[row.CompanyID] = key
		owners[key] = row.CompanyID
		result = append(result, Binding{CompanyID: row.CompanyID, Token: token, ServiceToken: key})
	}
	r.fingerprints = fingerprints
	r.keys, r.owners, r.expires = keys, owners, now.Add(30*time.Second)
	return result, nil
}
