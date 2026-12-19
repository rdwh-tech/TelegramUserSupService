package broadcasts

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type repositoryStub struct {
	campaigns  map[uuid.UUID]Campaign
	recipients []Recipient
	events     []Event
	saves      int
	locked     bool
}

func (r *repositoryStub) WithinCompany(_ context.Context, _ uuid.UUID, fn func(Repository) error) error {
	return fn(r)
}

func (r *repositoryStub) Create(_ context.Context, campaign Campaign) (bool, error) {
	for _, existing := range r.campaigns {
		if existing.CompanyID == campaign.CompanyID && existing.RequestKey == campaign.RequestKey {
			return false, nil
		}
	}
	r.campaigns[campaign.ID] = campaign
	return true, nil
}

func (r *repositoryStub) ByRequestKey(_ context.Context, companyID, key uuid.UUID) (Campaign, error) {
	for _, campaign := range r.campaigns {
		if campaign.CompanyID == companyID && campaign.RequestKey == key {
			return campaign, nil
		}
	}
	return Campaign{}, ErrNotFound
}

func (r *repositoryStub) Campaign(_ context.Context, companyID, id uuid.UUID, lock bool) (Campaign, error) {
	r.locked = lock
	campaign, found := r.campaigns[id]
	if !found || campaign.CompanyID != companyID {
		return Campaign{}, ErrNotFound
	}
	return campaign, nil
}

func (r *repositoryStub) SnapshotRecipients(_ context.Context, _, _ uuid.UUID) (int, error) {
	return len(r.recipients), nil
}

func (r *repositoryStub) SetTotal(_ context.Context, _, id uuid.UUID, total int) error {
	campaign := r.campaigns[id]
	campaign.TotalRecipients = total
	r.campaigns[id] = campaign
	return nil
}

func (r *repositoryStub) EmitRequested(_ context.Context, event Event) error {
	r.events = append(r.events, event)
	return nil
}

func (r *repositoryStub) Recipients(_ context.Context, _, _ uuid.UUID, after uuid.UUID, limit int) ([]Recipient, error) {
	items := make([]Recipient, 0, limit)
	for _, recipient := range r.recipients {
		if recipient.ClientID.String() > after.String() {
			items = append(items, recipient)
			if len(items) == limit {
				break
			}
		}
	}
	return items, nil
}

func (r *repositoryStub) SaveProgress(_ context.Context, _, id uuid.UUID, sent, failed int, completedAt *time.Time) error {
	campaign := r.campaigns[id]
	campaign.SentCount, campaign.FailedCount = sent, failed
	if completedAt != nil {
		campaign.Status, campaign.CompletedAt = "completed", completedAt
	}
	r.campaigns[id] = campaign
	r.saves++
	return nil
}

func admin(companyID uuid.UUID) auth.Principal {
	return auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: &companyID, Role: auth.RoleAdmin}}
}

func TestCreateBroadcastIsIdempotentAndAdminOnly(t *testing.T) {
	companyID, key := uuid.New(), uuid.New()
	repo := &repositoryStub{campaigns: make(map[uuid.UUID]Campaign), recipients: []Recipient{{ClientID: uuid.New()}, {ClientID: uuid.New()}}}
	service, err := NewService(repo, nil)
	if err != nil {
		t.Fatal(err)
	}
	principal := admin(companyID)
	campaign, created, err := service.Create(context.Background(), principal, key, " Hello clients ", "plain")
	if err != nil || !created || campaign.TotalRecipients != 2 || campaign.MessageText != "Hello clients" || len(repo.events) != 1 {
		t.Fatalf("created campaign: %+v created=%v events=%d err=%v", campaign, created, len(repo.events), err)
	}
	replayed, created, err := service.Create(context.Background(), principal, key, "Hello clients", "plain")
	if err != nil || created || replayed.ID != campaign.ID || len(repo.events) != 1 {
		t.Fatalf("replayed campaign: %+v created=%v events=%d err=%v", replayed, created, len(repo.events), err)
	}
	if _, _, err = service.Create(context.Background(), principal, key, "Different", "plain"); !errors.Is(err, ErrConflict) {
		t.Fatalf("reused key: %v", err)
	}
	principal.User.Role = auth.RoleOperatorL1
	if _, _, err = service.Create(context.Background(), principal, uuid.New(), "Hello", "plain"); !errors.Is(err, ErrForbidden) {
		t.Fatalf("operator started campaign: %v", err)
	}
}

func TestRecipientCursorKeepsCampaignBoundary(t *testing.T) {
	companyID, campaignID := uuid.New(), uuid.New()
	ids := []uuid.UUID{uuid.MustParse("00000000-0000-4000-8000-000000000001"),
		uuid.MustParse("00000000-0000-4000-8000-000000000002"), uuid.MustParse("00000000-0000-4000-8000-000000000003")}
	repo := &repositoryStub{campaigns: map[uuid.UUID]Campaign{campaignID: {ID: campaignID, CompanyID: companyID}},
		recipients: []Recipient{{ClientID: ids[0], TelegramChatID: 1}, {ClientID: ids[1], TelegramChatID: 2}, {ClientID: ids[2], TelegramChatID: 3}}}
	service, _ := NewService(repo, nil)
	first, err := service.Recipients(context.Background(), companyID, campaignID, "", 2)
	if err != nil || len(first.Items) != 2 || first.NextCursor == nil {
		t.Fatalf("first page: %+v %v", first, err)
	}
	second, err := service.Recipients(context.Background(), companyID, campaignID, *first.NextCursor, 2)
	if err != nil || len(second.Items) != 1 || second.Items[0].ClientID != ids[2] || second.NextCursor != nil {
		t.Fatalf("second page: %+v %v", second, err)
	}
	if _, err = service.Recipients(context.Background(), companyID, uuid.New(), *first.NextCursor, 2); !errors.Is(err, ErrValidation) {
		t.Fatalf("cursor from other campaign: %v", err)
	}
	if _, err = service.Recipients(context.Background(), uuid.New(), campaignID, "", 2); !errors.Is(err, ErrNotFound) {
		t.Fatalf("cross-tenant recipients: %v", err)
	}
}

func TestProgressIsCumulativeAndCompletionIsIdempotent(t *testing.T) {
	companyID, campaignID := uuid.New(), uuid.New()
	repo := &repositoryStub{campaigns: map[uuid.UUID]Campaign{campaignID: {ID: campaignID, CompanyID: companyID,
		Status: "in_progress", TotalRecipients: 5}}}
	service, _ := NewService(repo, nil)
	for _, report := range []struct {
		sent, failed int
		finished     bool
	}{
		{2, 1, false}, {1, 1, false}, {4, 1, true}, {2, 1, true},
	} {
		if err := service.Progress(context.Background(), companyID, campaignID, report.sent, report.failed, report.finished); err != nil {
			t.Fatal(err)
		}
	}
	campaign := repo.campaigns[campaignID]
	if !repo.locked || repo.saves != 2 || campaign.SentCount != 4 || campaign.FailedCount != 1 || campaign.Status != "completed" || campaign.CompletedAt == nil {
		t.Fatalf("cumulative progress: %+v saves=%d locked=%v", campaign, repo.saves, repo.locked)
	}
	if err := service.Progress(context.Background(), companyID, campaignID, 6, 0, false); !errors.Is(err, ErrValidation) {
		t.Fatalf("overflow after completion: %v", err)
	}
}

func TestProgressRejectsEarlyFinishAndOverflow(t *testing.T) {
	companyID, campaignID := uuid.New(), uuid.New()
	repo := &repositoryStub{campaigns: map[uuid.UUID]Campaign{campaignID: {ID: campaignID, CompanyID: companyID,
		Status: "in_progress", TotalRecipients: 3}}}
	service, _ := NewService(repo, nil)
	for _, report := range []struct {
		sent, failed int
		finished     bool
	}{{1, 1, true}, {3, 1, false}, {-1, 0, false}} {
		if err := service.Progress(context.Background(), companyID, campaignID, report.sent, report.failed, report.finished); !errors.Is(err, ErrValidation) {
			t.Fatalf("invalid report %+v: %v", report, err)
		}
	}
	if repo.saves != 0 {
		t.Fatal("invalid progress was persisted")
	}
}

func TestMarkdownCampaignSnapshotAndReplay(t *testing.T) {
	repo := &repositoryStub{campaigns: make(map[uuid.UUID]Campaign)}
	service, err := NewService(repo, nil)
	if err != nil {
		t.Fatal(err)
	}
	p, key, ctx := admin(uuid.New()), uuid.New(), context.Background()
	for _, invalid := range []string{"{{first_name}}", "[link](javascript:x)"} {
		if _, _, err := service.Create(ctx, p, key, invalid, "md1"); err == nil || len(repo.events) != 0 || len(repo.campaigns) != 0 {
			t.Fatal(invalid, err)
		}
	}
	const src = "👋 **Привет**"
	first, created, err := service.Create(ctx, p, key, src, "md1")
	if err != nil || !created || len(repo.events) != 1 {
		t.Fatal(first, err)
	}
	var event struct {
		Text     string          `json:"message_text"`
		Entities json.RawMessage `json:"entities"`
	}
	if err = json.Unmarshal(repo.events[0].Payload, &event); err != nil || event.Text != "👋 Привет" || string(event.Entities) != string(first.Entities) || string(first.Entities) != `[{"type":"bold","offset":3,"length":6}]` {
		t.Fatal(event, err)
	}
	replay, created, err := service.Create(ctx, p, key, src, "md1")
	if err != nil || created || replay.ID != first.ID {
		t.Fatal(replay, err)
	}
	for _, change := range []struct{ text, format string }{{event.Text, "plain"}, {"👋 *Привет*", "md1"}} {
		if _, _, err := service.Create(ctx, p, key, change.text, change.format); !errors.Is(err, ErrConflict) {
			t.Fatal(change, err)
		}
	}
	if len(repo.events) != 1 {
		t.Fatalf("published %d events", len(repo.events))
	}
}
