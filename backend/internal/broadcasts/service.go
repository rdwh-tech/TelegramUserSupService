package broadcasts

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
	"log/slog"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type Service struct {
	repo Repository
	log  *slog.Logger
	now  func() time.Time
}

func NewService(repo Repository, log *slog.Logger) (*Service, error) {
	if repo == nil {
		return nil, ErrValidation
	}
	if log == nil {
		log = slog.Default()
	}
	return &Service{repo: repo, log: log.With("layer", "service", "component", "broadcasts"), now: func() time.Time { return time.Now().UTC() }}, nil
}

func adminCompany(p auth.Principal) (uuid.UUID, error) {
	if p.User.CompanyID == nil || p.User.IsBlocked || p.User.Role != auth.RoleAdmin {
		return uuid.Nil, ErrForbidden
	}
	return *p.User.CompanyID, nil
}

func (s *Service) Create(ctx context.Context, principal auth.Principal, requestKey uuid.UUID, message, format string) (Campaign, bool, error) {
	companyID, err := adminCompany(principal)
	if err != nil {
		return Campaign{}, false, err
	}
	doc, err := richtext.Parse(message, format, 20000)
	if err != nil {
		return Campaign{}, false, err
	}
	message = doc.Text
	if requestKey == uuid.Nil || message == "" || utf8.RuneCountInString(message) > 20000 {
		return Campaign{}, false, ErrValidation
	}
	now := s.now()
	campaign := Campaign{ID: uuid.New(), CompanyID: companyID, CreatedByUserID: principal.User.ID,
		RequestKey: requestKey, MessageText: message, Source: doc.Source, Entities: doc.JSON(), Status: "in_progress", StartedAt: now, CreatedAt: now}
	created := false
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		var e error
		created, e = repo.Create(ctx, campaign)
		if e != nil {
			return e
		}
		if !created {
			campaign, e = repo.ByRequestKey(ctx, companyID, requestKey)
			if e != nil {
				return e
			}
			if campaign.MessageText != message || !sameSource(campaign.Source, doc.Source) {
				return ErrConflict
			}
			return nil
		}
		campaign.TotalRecipients, e = repo.SnapshotRecipients(ctx, companyID, campaign.ID)
		if e != nil {
			return e
		}
		if e = repo.SetTotal(ctx, companyID, campaign.ID, campaign.TotalRecipients); e != nil {
			return e
		}
		payload, e := json.Marshal(map[string]any{"campaign_id": campaign.ID, "message_text": message, "entities": doc.Entities,
			"total_recipients": campaign.TotalRecipients})
		if e != nil {
			return e
		}
		correlationID, e := uuid.Parse(requestctx.RequestID(ctx))
		if e != nil {
			correlationID = uuid.New()
		}
		return repo.EmitRequested(ctx, Event{CompanyID: companyID, CampaignID: campaign.ID,
			CorrelationID: correlationID, Payload: payload, OccurredAt: now})
	})
	if err != nil {
		return Campaign{}, false, err
	}
	s.log.Info("broadcast campaign prepared", "request_id", requestctx.RequestID(ctx), "campaign_id", campaign.ID,
		"company_id", companyID, "recipient_count", campaign.TotalRecipients, "created", created)
	return campaign, created, nil
}

func sameSource(a, b *string) bool { return a == b || a != nil && b != nil && *a == *b }
func (s *Service) Get(ctx context.Context, principal auth.Principal, campaignID uuid.UUID) (Campaign, error) {
	companyID, err := adminCompany(principal)
	if err != nil {
		return Campaign{}, err
	}
	if campaignID == uuid.Nil {
		return Campaign{}, ErrValidation
	}
	var campaign Campaign
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		var e error
		campaign, e = repo.Campaign(ctx, companyID, campaignID, false)
		return e
	})
	return campaign, err
}

func (s *Service) Recipients(ctx context.Context, companyID, campaignID uuid.UUID, cursor string, limit int) (RecipientPage, error) {
	if companyID == uuid.Nil || campaignID == uuid.Nil || limit < 1 || limit > 500 {
		return RecipientPage{}, ErrValidation
	}
	after, err := decodeCursor(campaignID, cursor)
	if err != nil {
		return RecipientPage{}, err
	}
	page := RecipientPage{Items: []Recipient{}}
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		if _, e := repo.Campaign(ctx, companyID, campaignID, false); e != nil {
			return e
		}
		items, e := repo.Recipients(ctx, companyID, campaignID, after, limit+1)
		if e != nil {
			return e
		}
		if items == nil {
			items = []Recipient{}
		}
		if len(items) > limit {
			items = items[:limit]
			next := encodeCursor(campaignID, items[len(items)-1].ClientID)
			page.NextCursor = &next
		}
		page.Items = items
		return nil
	})
	return page, err
}

func (s *Service) Progress(ctx context.Context, companyID, campaignID uuid.UUID, sent, failed int, finished bool) error {
	if companyID == uuid.Nil || campaignID == uuid.Nil || sent < 0 || failed < 0 {
		return ErrValidation
	}
	recorded := false
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		campaign, err := repo.Campaign(ctx, companyID, campaignID, true)
		if err != nil {
			return err
		}
		if sent > campaign.TotalRecipients || failed > campaign.TotalRecipients-sent {
			return ErrValidation
		}
		if campaign.Status == "completed" {
			return nil
		}
		if campaign.Status != "in_progress" {
			return ErrValidation
		}
		if sent < campaign.SentCount {
			sent = campaign.SentCount
		}
		if failed < campaign.FailedCount {
			failed = campaign.FailedCount
		}
		if sent > campaign.TotalRecipients || failed > campaign.TotalRecipients-sent || finished && sent+failed != campaign.TotalRecipients {
			return ErrValidation
		}
		if sent == campaign.SentCount && failed == campaign.FailedCount && !finished {
			return nil
		}
		var completedAt *time.Time
		if finished {
			at := s.now()
			completedAt = &at
		}
		if err = repo.SaveProgress(ctx, companyID, campaignID, sent, failed, completedAt); err != nil {
			return err
		}
		recorded = true
		return nil
	})
	if err == nil && recorded {
		s.log.Info("broadcast progress recorded", "request_id", requestctx.RequestID(ctx), "campaign_id", campaignID,
			"sent", sent, "failed", failed, "finished", finished)
	}
	return err
}

func encodeCursor(campaignID, clientID uuid.UUID) string {
	var data [32]byte
	copy(data[:16], campaignID[:])
	copy(data[16:], clientID[:])
	return base64.RawURLEncoding.EncodeToString(data[:])
}

func decodeCursor(campaignID uuid.UUID, cursor string) (uuid.UUID, error) {
	if cursor == "" {
		return uuid.Nil, nil
	}
	data, err := base64.RawURLEncoding.DecodeString(cursor)
	if err != nil || len(data) != 32 {
		return uuid.Nil, ErrValidation
	}
	var encodedCampaign, clientID uuid.UUID
	copy(encodedCampaign[:], data[:16])
	copy(clientID[:], data[16:])
	if encodedCampaign != campaignID || clientID == uuid.Nil {
		return uuid.Nil, ErrValidation
	}
	return clientID, nil
}
