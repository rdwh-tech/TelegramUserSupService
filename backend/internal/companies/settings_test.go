package companies

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type settingsRepoStub struct {
	company        Company
	config         BotSettings
	faqs           map[uuid.UUID]FAQ
	days           []Schedule
	policy         SLA
	snapshots      int
	events         []string
	eventErr       error
	replacementErr error
	detached       bool
}

func (r *settingsRepoStub) WithinCompany(_ context.Context, id uuid.UUID, fn func(SettingsRepository) error) error {
	if id != r.company.ID {
		return ErrSettingsNotFound
	}
	return fn(r)
}
func (r *settingsRepoStub) Company(_ context.Context, id uuid.UUID) (Company, error) {
	if id != r.company.ID {
		return Company{}, ErrSettingsNotFound
	}
	return r.company, nil
}
func (r *settingsRepoStub) BotSettings(_ context.Context, id uuid.UUID, _ bool) (BotSettings, error) {
	if id != r.company.ID {
		return BotSettings{}, ErrSettingsNotFound
	}
	return r.config, nil
}
func (r *settingsRepoStub) SaveBotSettings(_ context.Context, value BotSettings) error {
	r.config = value
	return nil
}
func (r *settingsRepoStub) ListFAQs(_ context.Context, id uuid.UUID, active bool) ([]FAQ, error) {
	if id != r.company.ID {
		return nil, ErrSettingsNotFound
	}
	var result []FAQ
	for _, value := range r.faqs {
		if !active || value.IsActive {
			result = append(result, value)
		}
	}
	return result, nil
}
func (r *settingsRepoStub) FAQ(_ context.Context, companyID, id uuid.UUID) (FAQ, error) {
	value, ok := r.faqs[id]
	if !ok || value.CompanyID != companyID {
		return FAQ{}, ErrSettingsNotFound
	}
	return value, nil
}
func (r *settingsRepoStub) CreateFAQ(_ context.Context, value FAQ) error {
	r.faqs[value.ID] = value
	return nil
}
func (r *settingsRepoStub) SaveFAQ(_ context.Context, value FAQ) error {
	r.faqs[value.ID] = value
	return nil
}
func (r *settingsRepoStub) DeleteFAQ(_ context.Context, companyID, id uuid.UUID) error {
	if _, err := r.FAQ(context.Background(), companyID, id); err != nil {
		return err
	}
	delete(r.faqs, id)
	return nil
}
func (r *settingsRepoStub) EmitSettingsEvent(_ context.Context, _ uuid.UUID, event string, _ []byte, _ time.Time) error {
	if r.eventErr != nil {
		return r.eventErr
	}
	r.events = append(r.events, event)
	return nil
}
func (r *settingsRepoStub) AuditSettings(context.Context, uuid.UUID, uuid.UUID, string, uuid.UUID, time.Time) error {
	return nil
}
func (r *settingsRepoStub) LockCompany(ctx context.Context, id uuid.UUID) (Company, error) {
	return r.Company(ctx, id)
}
func (r *settingsRepoStub) SaveCompany(_ context.Context, value Company) error {
	r.company = value
	return nil
}
func (r *settingsRepoStub) Schedule(context.Context, uuid.UUID) ([]Schedule, error) {
	return r.days, nil
}
func (r *settingsRepoStub) SaveSchedule(_ context.Context, _ uuid.UUID, days []Schedule) error {
	r.days = days
	return nil
}
func (r *settingsRepoStub) SnapshotSchedule(context.Context, uuid.UUID, bool) error {
	r.snapshots++
	return nil
}
func (r *settingsRepoStub) ActiveSLA(context.Context, uuid.UUID) (SLA, error) { return r.policy, nil }
func (r *settingsRepoStub) SaveSLA(_ context.Context, next SLA, _ uuid.UUID) error {
	r.policy = next
	return nil
}
func (r *settingsRepoStub) AuditCompanyChange(context.Context, uuid.UUID, uuid.UUID, string, time.Time) error {
	return nil
}

type verifierStub struct {
	username string
	err      error
	calls    int
}

func (v *verifierStub) Verify(context.Context, string) (string, error) {
	v.calls++
	return v.username, v.err
}

func settingsFixture(t *testing.T) (*SettingsService, *settingsRepoStub, *verifierStub, auth.Principal) {
	t.Helper()
	id := uuid.New()
	repo := &settingsRepoStub{company: Company{ID: id, Name: "Company", IsActive: true},
		config: BotSettings{ID: uuid.New(), CompanyID: id, WelcomeMessage: "Hello"}, faqs: map[uuid.UUID]FAQ{}}
	verifier := &verifierStub{username: "test_bot"}
	service, err := NewSettingsService(repo, verifier, "test-secret", nil)
	if err != nil {
		t.Fatal(err)
	}
	principal := auth.Principal{User: auth.User{CompanyID: &id, Role: auth.RoleAdmin}}
	return service, repo, verifier, principal
}

func TestSettingsServiceBotTokenAndWelcomeMessage(t *testing.T) {
	service, repo, verifier, admin := settingsFixture(t)
	token := "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	welcome := "Добро пожаловать"
	result, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &token, WelcomeMessage: &welcome})
	if err != nil {
		t.Fatal(err)
	}
	if verifier.calls != 1 || result.Username == nil || *result.Username != "test_bot" || !result.IsConnected || result.WelcomeMessage != welcome {
		t.Fatalf("updated settings=%+v verifier=%+v", result, verifier)
	}
	if result.TokenHash != fmt.Sprintf("%x", sha256.Sum256([]byte(token))) || len(result.TokenCiphertext) == 0 || string(result.TokenCiphertext) == token {
		t.Fatalf("token was not stored as hash and ciphertext")
	}
	if len(repo.events) != 1 || repo.events[0] != "company.config_updated" {
		t.Fatalf("events=%v", repo.events)
	}
	plaintext, err := service.BotToken(context.Background(), *admin.User.CompanyID)
	if err != nil || plaintext != token {
		t.Fatalf("decrypt bot token: %v", err)
	}
	other := "987654321:ABCDEFGHIJKLMNOPQRSTUV"
	_, err = service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &other})
	if !errors.Is(err, ErrBotReplacementDeferred) {
		t.Fatalf("replacement error=%v", err)
	}
	if _, err = service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &token}); err != nil {
		t.Fatal(err)
	}
	if len(repo.events) != 1 {
		t.Fatalf("unchanged settings emitted event: %v", repo.events)
	}
}

func TestSettingsServiceRejectsInvalidInputAndUnauthorizedWrites(t *testing.T) {
	service, repo, verifier, admin := settingsFixture(t)
	invalid := "https://bad.example/x"
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &invalid}); !errors.Is(err, ErrSettingsValidation) {
		t.Fatalf("invalid token error=%v", err)
	}
	if verifier.calls != 0 {
		t.Fatal("invalid token sent to verifier")
	}
	operator := admin
	operator.User.Role = auth.RoleOperatorL1
	if _, err := service.CreateFAQ(context.Background(), operator, "Q", "A", 0, "plain"); !errors.Is(err, auth.ErrAccessDenied) {
		t.Fatalf("operator error=%v", err)
	}
	if _, err := service.UpdateBotSettings(context.Background(), operator, BotSettingsPatch{WelcomeMessage: ptr("Hello")}); !errors.Is(err, auth.ErrAccessDenied) {
		t.Fatalf("operator settings error=%v", err)
	}
	if _, err := service.CreateFAQ(context.Background(), admin, " ", "Answer", 0, "plain"); !errors.Is(err, ErrSettingsValidation) {
		t.Fatalf("empty question error=%v", err)
	}
	if len(repo.faqs) != 0 {
		t.Fatal("invalid FAQ persisted")
	}
	verifier.err = ErrTokenInvalid
	valid := "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	if _, err := service.UpdateBotSettings(context.Background(), admin, BotSettingsPatch{Token: &valid}); !errors.Is(err, ErrTokenInvalid) {
		t.Fatalf("Telegram rejection=%v", err)
	}
}

func TestSettingsServiceFAQAndBotReads(t *testing.T) {
	service, repo, _, admin := settingsFixture(t)
	created, err := service.CreateFAQ(context.Background(), admin, " Question ", " Answer ", 3, "plain")
	if err != nil {
		t.Fatal(err)
	}
	if created.Question != "Question" || created.Answer != "Answer" || !created.IsActive {
		t.Fatalf("created=%+v", created)
	}
	active := false
	updated, err := service.UpdateFAQ(context.Background(), admin, created.ID, FAQPatch{IsActive: &active})
	if err != nil || updated.IsActive {
		t.Fatalf("updated=%+v error=%v", updated, err)
	}
	botFAQ, err := service.BotFAQs(context.Background(), repo.company.ID)
	if err != nil || len(botFAQ) != 0 {
		t.Fatalf("bot FAQ=%+v error=%v", botFAQ, err)
	}
	webFAQ, err := service.ListFAQs(context.Background(), admin)
	if err != nil || len(webFAQ) != 1 {
		t.Fatalf("web FAQ=%+v error=%v", webFAQ, err)
	}
	config, err := service.BotConfig(context.Background(), repo.company.ID)
	if err != nil || config.CompanyName != "Company" || config.WelcomeMessage != "Hello" {
		t.Fatalf("bot config=%+v error=%v", config, err)
	}
	if err := service.DeleteFAQ(context.Background(), admin, created.ID); err != nil {
		t.Fatal(err)
	}
	if len(repo.events) != 3 {
		t.Fatalf("FAQ event count=%d", len(repo.events))
	}
	if err := service.DeleteFAQ(context.Background(), admin, created.ID); !errors.Is(err, ErrSettingsNotFound) {
		t.Fatalf("missing FAQ error=%v", err)
	}
}

func ptr(value string) *string { return &value }

func (r *settingsRepoStub) PrepareBotReplacement(_ context.Context, _ uuid.UUID, different bool) error {
	r.detached = different
	return r.replacementErr
}

func TestConfirmedBotReplacement(t *testing.T) {
	s, repo, v, admin := settingsFixture(t)
	ctx := context.Background()
	set := func(token string) error {
		_, err := s.UpdateBotSettings(ctx, admin, BotSettingsPatch{Token: &token, ReplaceBot: true})
		return err
	}
	const first = "123456789:ABCDEFGHIJKLMNOPQRSTUV"
	const second = "987654321:ABCDEFGHIJKLMNOPQRSTUV"
	if err := set(first); err != nil {
		t.Fatal(err)
	}
	v.err = ErrTokenInvalid
	if err := set(second); !errors.Is(err, ErrTokenInvalid) {
		t.Fatal(err)
	}
	v.err = nil
	repo.replacementErr = ErrBotBusy
	if err := set(second); !errors.Is(err, ErrBotBusy) {
		t.Fatal(err)
	}
	if token, err := s.BotToken(ctx, repo.company.ID); err != nil || token != first {
		t.Fatal("failed replacement lost old binding")
	}
	repo.replacementErr = nil
	if err := set(second); err != nil || !repo.detached {
		t.Fatal("new bot should detach old chats", err)
	}
	if err := set(second + "x"); err != nil || repo.detached {
		t.Fatal("rotation must preserve chats", err)
	}
}
