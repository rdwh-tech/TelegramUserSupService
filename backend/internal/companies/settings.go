package companies

import (
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
	"log/slog"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

var (
	ErrSettingsValidation     = errors.New("invalid company settings")
	ErrSettingsNotFound       = errors.New("company setting not found")
	ErrTokenInvalid           = errors.New("invalid Telegram bot token")
	ErrBotBusy                = errors.New("bot has active work")
	ErrBotReplacementDeferred = errors.New("bot replacement is deferred")
)

type BotSettings struct {
	Entities json.RawMessage
	Source   *string

	ID              uuid.UUID
	CompanyID       uuid.UUID
	TokenHash       string
	TokenCiphertext []byte
	Username        *string
	WelcomeMessage  string
	IsConnected     bool
	CreatedAt       time.Time
	UpdatedAt       time.Time
}

type FAQ struct {
	Entities json.RawMessage
	Source   *string

	ID        uuid.UUID
	CompanyID uuid.UUID
	Question  string
	Answer    string
	SortOrder int
	IsActive  bool
	CreatedAt time.Time
	UpdatedAt time.Time
}

type FAQPatch struct {
	Format    string
	Question  *string
	Answer    *string
	SortOrder *int
	IsActive  *bool
}

type BotSettingsPatch struct {
	ReplaceBot     bool
	Format         string
	Token          *string
	WelcomeMessage *string
}

type BotPublicConfig struct {
	Entities json.RawMessage

	CompanyID        uuid.UUID
	CompanyName      string
	IsCompanyActive  bool
	WelcomeMessage   string
	AttachmentLimits AttachmentLimits
	UpdatedAt        time.Time
}

type AttachmentLimits struct {
	MaxFileSizeBytes   int
	PhotoMIMETypes     []string
	DocumentExtensions []string
}

type SettingsRepository interface {
	WithinCompany(context.Context, uuid.UUID, func(SettingsRepository) error) error
	Company(context.Context, uuid.UUID) (Company, error)
	BotSettings(context.Context, uuid.UUID, bool) (BotSettings, error)
	PrepareBotReplacement(context.Context, uuid.UUID, bool) error
	SaveBotSettings(context.Context, BotSettings) error
	ListFAQs(context.Context, uuid.UUID, bool) ([]FAQ, error)
	FAQ(context.Context, uuid.UUID, uuid.UUID) (FAQ, error)
	CreateFAQ(context.Context, FAQ) error
	SaveFAQ(context.Context, FAQ) error
	DeleteFAQ(context.Context, uuid.UUID, uuid.UUID) error
	EmitSettingsEvent(context.Context, uuid.UUID, string, []byte, time.Time) error
	AuditSettings(context.Context, uuid.UUID, uuid.UUID, string, uuid.UUID, time.Time) error
	LockCompany(context.Context, uuid.UUID) (Company, error)
	SaveCompany(context.Context, Company) error
	Schedule(context.Context, uuid.UUID) ([]Schedule, error)
	SaveSchedule(context.Context, uuid.UUID, []Schedule) error
	SnapshotSchedule(context.Context, uuid.UUID, bool) error
	ActiveSLA(context.Context, uuid.UUID) (SLA, error)
	SaveSLA(context.Context, SLA, uuid.UUID) error
	AuditCompanyChange(context.Context, uuid.UUID, uuid.UUID, string, time.Time) error
}

type BotTokenVerifier interface {
	Verify(context.Context, string) (string, error)
}

type SettingsService struct {
	repo     SettingsRepository
	verifier BotTokenVerifier
	key      [32]byte
	now      func() time.Time
	logger   *slog.Logger
}

// The API secret remains outside the database; a domain-separated key keeps
// encrypted Telegram credentials independent from JWT signing operations.
func NewSettingsService(repo SettingsRepository, verifier BotTokenVerifier, apiSecret string, logger *slog.Logger) (*SettingsService, error) {
	if repo == nil || verifier == nil || apiSecret == "" {
		return nil, ErrSettingsValidation
	}
	if logger == nil {
		logger = slog.Default()
	}
	return &SettingsService{repo: repo, verifier: verifier, key: sha256.Sum256([]byte("bot-token-encryption:v1:" + apiSecret)), now: func() time.Time { return time.Now().UTC() }, logger: logger.With("layer", "service", "component", "company_settings")}, nil
}

func companyFor(p auth.Principal, write bool) (uuid.UUID, error) {
	if p.User.IsBlocked || p.User.CompanyID == nil || *p.User.CompanyID == uuid.Nil {
		return uuid.Nil, auth.ErrAccessDenied
	}
	if write && p.User.Role != auth.RoleAdmin {
		return uuid.Nil, auth.ErrAccessDenied
	}
	return *p.User.CompanyID, nil
}

func (s *SettingsService) GetBotSettings(ctx context.Context, p auth.Principal) (BotSettings, error) {
	id, err := companyFor(p, false)
	if err != nil {
		return BotSettings{}, err
	}
	var result BotSettings
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		var e error
		result, e = repo.BotSettings(ctx, id, false)
		return e
	})
	return result, err
}

func (s *SettingsService) UpdateBotSettings(ctx context.Context, p auth.Principal, patch BotSettingsPatch) (BotSettings, error) {
	id, err := companyFor(p, true)
	if err != nil {
		return BotSettings{}, err
	}
	if patch.WelcomeMessage == nil && (patch.Token == nil || patch.Format != "") {
		return BotSettings{}, ErrSettingsValidation
	}
	if patch.WelcomeMessage != nil && (strings.TrimSpace(*patch.WelcomeMessage) == "") {
		return BotSettings{}, ErrSettingsValidation
	}
	var welcome richtext.Document
	if patch.WelcomeMessage != nil {
		welcome, err = richtext.Parse(*patch.WelcomeMessage, patch.Format, 4000)
		if err != nil {
			return BotSettings{}, err
		}
	}
	var encrypted []byte
	var tokenHash, username, previousHash string
	if patch.Token != nil {
		if !validBotToken(*patch.Token) {
			return BotSettings{}, ErrSettingsValidation
		}
		tokenHash = fmt.Sprintf("%x", sha256.Sum256([]byte(*patch.Token)))
		current, readErr := s.GetBotSettings(ctx, p)
		if readErr != nil {
			return BotSettings{}, readErr
		}
		previousHash = current.TokenHash
		if previousHash != "" && previousHash != tokenHash && !patch.ReplaceBot {
			return BotSettings{}, ErrBotReplacementDeferred
		}
		username, err = s.verifier.Verify(ctx, *patch.Token)
		if err != nil {
			return BotSettings{}, err
		}
		encrypted, err = s.encrypt(*patch.Token)
		if err != nil {
			return BotSettings{}, fmt.Errorf("encrypt bot token: %w", err)
		}
	}
	var result BotSettings
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		current, e := repo.BotSettings(ctx, id, true)
		if e != nil {
			return e
		}
		changed := make([]string, 0, 1)
		tokenChanged := patch.Token != nil && (tokenHash != current.TokenHash || len(current.TokenCiphertext) == 0)
		if tokenChanged {
			if current.TokenHash != previousHash {
				return ErrBotReplacementDeferred
			}
			if previousHash != "" && tokenHash != previousHash {
				previous, err := s.decrypt(current.TokenCiphertext)
				if err != nil {
					return fmt.Errorf("read previous bot identity: %w", err)
				}
				oldID, _, _ := strings.Cut(previous, ":")
				newID, _, _ := strings.Cut(*patch.Token, ":")
				if err := repo.PrepareBotReplacement(ctx, id, oldID != newID); err != nil {
					return err
				}
			}
			current.TokenHash, current.TokenCiphertext, current.Username, current.IsConnected = tokenHash, encrypted, &username, true
		}
		oldSource, oldFormat := richtext.Editable(current.WelcomeMessage, current.Source)
		newSource, newFormat := richtext.Editable(welcome.Text, welcome.Source)
		changedStyle := patch.Format != "" && (oldFormat != newFormat || oldSource != newSource)
		if patch.WelcomeMessage != nil && (welcome.Text != current.WelcomeMessage || changedStyle) {
			current.WelcomeMessage = welcome.Text
			current.Source = welcome.Source
			current.Entities = welcome.JSON()
			changed = append(changed, "welcome_message")
		}
		if len(changed) == 0 && !tokenChanged {
			result = current
			return nil
		}
		current.UpdatedAt = s.now()
		if e = repo.SaveBotSettings(ctx, current); e != nil {
			return e
		}
		if e = repo.AuditSettings(ctx, id, p.User.ID, "bot_config", current.ID, current.UpdatedAt); e != nil {
			return e
		}
		if len(changed) > 0 {
			payload, _ := json.Marshal(map[string]any{"changed": changed})
			if e = repo.EmitSettingsEvent(ctx, id, "company.config_updated", payload, current.UpdatedAt); e != nil {
				return e
			}
		}
		result = current
		return nil
	})
	if err == nil {
		s.logger.Info("bot settings updated", "request_id", requestctx.RequestID(ctx), "company_id", id)
	}
	return result, err
}

func validBotToken(token string) bool {
	if len(token) < 20 || len(token) > 255 {
		return false
	}
	id, secret, ok := strings.Cut(token, ":")
	if !ok || id == "" || len(secret) < 16 {
		return false
	}
	for _, r := range id {
		if r < '0' || r > '9' {
			return false
		}
	}
	for _, r := range secret {
		switch {
		case r >= 'A' && r <= 'Z', r >= 'a' && r <= 'z', r >= '0' && r <= '9', r == '_', r == '-':
			continue
		default:
			return false
		}
	}
	return true
}

func (s *SettingsService) encrypt(token string) ([]byte, error) {
	block, err := aes.NewCipher(s.key[:])
	if err != nil {
		return nil, err
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, aead.NonceSize())
	if _, err = rand.Read(nonce); err != nil {
		return nil, err
	}
	return aead.Seal(nonce, nonce, []byte(token), nil), nil
}

// BotToken is used by the internal Telegram file downloader. The plaintext
// must never be logged or included in an error returned to an HTTP client.
func (s *SettingsService) BotToken(ctx context.Context, companyID uuid.UUID) (string, error) {
	var ciphertext []byte
	err := s.repo.WithinCompany(ctx, companyID, func(repo SettingsRepository) error {
		cfg, loadErr := repo.BotSettings(ctx, companyID, false)
		if loadErr != nil {
			return loadErr
		}
		if !cfg.IsConnected || len(cfg.TokenCiphertext) == 0 {
			return ErrSettingsNotFound
		}
		ciphertext = cfg.TokenCiphertext
		return nil
	})
	if err != nil {
		return "", err
	}
	return s.decrypt(ciphertext)
}

func (s *SettingsService) decrypt(ciphertext []byte) (string, error) {
	block, err := aes.NewCipher(s.key[:])
	if err != nil {
		return "", err
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return "", err
	}
	if len(ciphertext) < aead.NonceSize() {
		return "", ErrSettingsValidation
	}
	token, err := aead.Open(nil, ciphertext[:aead.NonceSize()], ciphertext[aead.NonceSize():], nil)
	if err != nil {
		return "", ErrSettingsValidation
	}
	return string(token), nil
}

func (s *SettingsService) BotConfig(ctx context.Context, companyID uuid.UUID) (BotPublicConfig, error) {
	var out BotPublicConfig
	err := s.repo.WithinCompany(ctx, companyID, func(repo SettingsRepository) error {
		company, err := repo.Company(ctx, companyID)
		if err != nil {
			return err
		}
		cfg, err := repo.BotSettings(ctx, companyID, false)
		if err != nil {
			return err
		}
		out = BotPublicConfig{CompanyID: companyID, CompanyName: company.Name, IsCompanyActive: company.IsActive,
			WelcomeMessage: cfg.WelcomeMessage, Entities: cfg.Entities, AttachmentLimits: AttachmentLimits{MaxFileSizeBytes: 20 * 1024 * 1024,
				PhotoMIMETypes: []string{"image/jpeg", "image/png", "image/webp"}, DocumentExtensions: []string{".pdf", ".docx", ".txt", ".zip"}}, UpdatedAt: cfg.UpdatedAt}
		return nil
	})
	return out, err
}

func (s *SettingsService) ListFAQs(ctx context.Context, p auth.Principal) ([]FAQ, error) {
	id, err := companyFor(p, false)
	if err != nil {
		return nil, err
	}
	return s.listFAQs(ctx, id, false)
}

func (s *SettingsService) BotFAQs(ctx context.Context, companyID uuid.UUID) ([]FAQ, error) {
	return s.listFAQs(ctx, companyID, true)
}

func (s *SettingsService) listFAQs(ctx context.Context, id uuid.UUID, activeOnly bool) ([]FAQ, error) {
	var result []FAQ
	err := s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		var e error
		result, e = repo.ListFAQs(ctx, id, activeOnly)
		return e
	})
	if result == nil {
		result = []FAQ{}
	}
	return result, err
}

func validateFAQ(question, answer string, order int) error {
	if strings.TrimSpace(question) == "" || utf8.RuneCountInString(question) > 500 || strings.TrimSpace(answer) == "" || utf8.RuneCountInString(answer) > 10000 || order < 0 {
		return ErrSettingsValidation
	}
	return nil
}

func (s *SettingsService) CreateFAQ(ctx context.Context, p auth.Principal, question, answer string, order int, format string) (FAQ, error) {
	id, err := companyFor(p, true)
	if err != nil {
		return FAQ{}, err
	}
	doc, err := richtext.Parse(answer, format, 10000)
	if err != nil {
		return FAQ{}, err
	}
	question, answer = strings.TrimSpace(question), doc.Text
	if err = validateFAQ(question, answer, order); err != nil {
		return FAQ{}, err
	}
	now := s.now()
	faq := FAQ{ID: uuid.New(), CompanyID: id, Question: question, Answer: answer, Source: doc.Source, Entities: doc.JSON(), SortOrder: order, IsActive: true, CreatedAt: now, UpdatedAt: now}
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		if e := repo.CreateFAQ(ctx, faq); e != nil {
			return e
		}
		if e := repo.AuditSettings(ctx, id, p.User.ID, "company_faq", faq.ID, now); e != nil {
			return e
		}
		return emitFAQ(ctx, repo, id, now)
	})
	if err == nil {
		s.logger.Info("FAQ created", "request_id", requestctx.RequestID(ctx), "company_id", id, "faq_id", faq.ID)
	}
	return faq, err
}

func (s *SettingsService) UpdateFAQ(ctx context.Context, p auth.Principal, faqID uuid.UUID, patch FAQPatch) (FAQ, error) {
	id, err := companyFor(p, true)
	if err != nil {
		return FAQ{}, err
	}
	if patch.Format != "" && patch.Answer == nil || faqID == uuid.Nil || patch.Question == nil && patch.Answer == nil && patch.SortOrder == nil && patch.IsActive == nil {
		return FAQ{}, ErrSettingsValidation
	}
	var result FAQ
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		faq, e := repo.FAQ(ctx, id, faqID)
		if e != nil {
			return e
		}
		if patch.Question != nil {
			faq.Question = strings.TrimSpace(*patch.Question)
		}
		if patch.Answer != nil && (patch.Format != "" || *patch.Answer != faq.Answer) {
			doc, parseErr := richtext.Parse(*patch.Answer, patch.Format, 10000)
			if parseErr != nil {
				return parseErr
			}
			faq.Answer = doc.Text
			faq.Entities = doc.JSON()
			faq.Source = doc.Source
		}
		if patch.SortOrder != nil {
			faq.SortOrder = *patch.SortOrder
		}
		if patch.IsActive != nil {
			faq.IsActive = *patch.IsActive
		}
		if e = validateFAQ(faq.Question, faq.Answer, faq.SortOrder); e != nil {
			return e
		}
		faq.UpdatedAt = s.now()
		if e = repo.SaveFAQ(ctx, faq); e != nil {
			return e
		}
		if e = repo.AuditSettings(ctx, id, p.User.ID, "company_faq", faq.ID, faq.UpdatedAt); e != nil {
			return e
		}
		if e = emitFAQ(ctx, repo, id, faq.UpdatedAt); e != nil {
			return e
		}
		result = faq
		return nil
	})
	if err == nil {
		s.logger.Info("FAQ updated", "request_id", requestctx.RequestID(ctx), "company_id", id, "faq_id", faqID)
	}
	return result, err
}

func (s *SettingsService) DeleteFAQ(ctx context.Context, p auth.Principal, faqID uuid.UUID) error {
	id, err := companyFor(p, true)
	if err != nil {
		return err
	}
	if faqID == uuid.Nil {
		return ErrSettingsValidation
	}
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		if e := repo.DeleteFAQ(ctx, id, faqID); e != nil {
			return e
		}
		at := s.now()
		if e := repo.AuditSettings(ctx, id, p.User.ID, "company_faq", faqID, at); e != nil {
			return e
		}
		return emitFAQ(ctx, repo, id, at)
	})
	if err == nil {
		s.logger.Info("FAQ deleted", "request_id", requestctx.RequestID(ctx), "company_id", id, "faq_id", faqID)
	}
	return err
}

func emitFAQ(ctx context.Context, repo SettingsRepository, id uuid.UUID, at time.Time) error {
	return repo.EmitSettingsEvent(ctx, id, "company.config_updated", []byte(`{"changed":["faq"]}`), at)
}
