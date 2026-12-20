package tickets

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"strings"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

func (s *Service) AuthenticateBot(ctx context.Context, token string) (uuid.UUID, error) {
	if len(token) < 32 || len(token) > 256 {
		return uuid.Nil, ErrInvalidServiceToken
	}
	if s.credentials != nil {
		if id := s.credentials.Lookup(token); id != uuid.Nil {
			return id, nil
		}
	}
	hash := sha256.Sum256([]byte(token))
	auth, err := s.repo.BotAuth(ctx, hex.EncodeToString(hash[:]))
	if err != nil {
		return uuid.Nil, err
	}
	if auth.CompanyID == uuid.Nil {
		return uuid.Nil, ErrInvalidServiceToken
	}
	if !auth.Active {
		return uuid.Nil, ErrCompanyInactive
	}
	return auth.CompanyID, nil
}

func (s *Service) CreateBotTicket(ctx context.Context, companyID uuid.UUID, in CreateInput) (BotTicketResult, error) {
	defer dispatch.Wake()
	if companyID == uuid.Nil || in.IdempotencyKey == uuid.Nil || normalizeClientInput(&in.ClientInput) != nil {
		return BotTicketResult{}, ErrValidation
	}
	canonical, _ := json.Marshal(struct {
		UserID, ChatID     int64
		Username, FullName *string
		FirstName          *string `json:",omitempty"`
		FirstNameSet       bool    `json:",omitempty"`
	}{in.TelegramUserID, in.TelegramChatID, in.Username, in.FullName, in.FirstName, in.FirstNameSet})
	hash := sha256.Sum256(canonical)
	requestHash := hex.EncodeToString(hash[:])
	var result BotTicketResult
	var replay bool
	var clientID uuid.UUID
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		if err := repo.LockIdempotency(ctx, companyID, in.IdempotencyKey); err != nil {
			return err
		}
		saved, err := repo.GetIdempotency(ctx, companyID, in.IdempotencyKey)
		if err != nil {
			return err
		}
		if saved != nil {
			if saved.RequestHash != requestHash {
				return ErrValidation
			}
			replay = true
			return json.Unmarshal(saved.Response, &result)
		}
		client, _, err := repo.UpsertClient(ctx, companyID, in.ClientInput)
		if err != nil {
			return err
		}
		clientID = client.ID
		if err := s.createClientTicket(ctx, repo, companyID, client, &result); err != nil {
			return err
		}
		body, err := json.Marshal(result)
		if err != nil {
			return err
		}
		return repo.SaveIdempotency(ctx, companyID, in.IdempotencyKey, requestHash, body, result.TicketID)
	})
	if err != nil {
		var activeError *ClientActiveError
		if errors.Is(err, ErrClientActive) && !errors.As(err, &activeError) && clientID != uuid.Nil {
			_ = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
				active, lookupErr := repo.ActiveForClient(ctx, companyID, clientID)
				if lookupErr == nil && active != nil {
					err = &ClientActiveError{TicketID: active.ID, TicketNumber: active.TicketNumber, Status: active.Status}
				}
				return lookupErr
			})
		}
		return BotTicketResult{}, err
	}
	s.log.Info("bot ticket created", "request_id", requestctx.RequestID(ctx), "ticket_id", result.TicketID, "replay", replay)
	return result, nil
}

func normalizeClientInput(in *ClientInput) error {
	if in == nil || in.TelegramUserID <= 0 || in.TelegramChatID <= 0 || in.FullName == nil {
		return ErrValidation
	}
	for _, field := range []*string{in.Username, in.FullName, in.FirstName} {
		if field != nil {
			*field = strings.TrimSpace(*field)
			if (field == in.FirstName && *field == "") || utf8.RuneCountInString(*field) > 255 {
				return ErrValidation
			}
		}
	}
	return nil
}

func (s *Service) UpsertBotClient(ctx context.Context, companyID uuid.UUID, in ClientInput) (BotClientResult, error) {
	if companyID == uuid.Nil || normalizeClientInput(&in) != nil {
		return BotClientResult{}, ErrValidation
	}
	var result BotClientResult
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		client, created, err := repo.UpsertClient(ctx, companyID, in)
		if err != nil {
			return err
		}
		result = BotClientResult{ClientID: client.ID, TelegramUserID: client.TelegramUserID, Created: created}
		return nil
	})
	if err != nil {
		return BotClientResult{}, err
	}
	s.log.Info("bot client upserted", "request_id", requestctx.RequestID(ctx), "client_id", result.ClientID, "created", result.Created)
	return result, nil
}

func (s *Service) GetBotClientContext(ctx context.Context, companyID uuid.UUID, telegramUserID int64) (BotClientContext, error) {
	if companyID == uuid.Nil || telegramUserID <= 0 {
		return BotClientContext{}, ErrValidation
	}
	var result BotClientContext
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		client, err := repo.ClientByTelegramID(ctx, companyID, telegramUserID)
		if err != nil || client == nil {
			return err
		}
		result.ClientID = &client.ID
		active, err := repo.ActiveForClient(ctx, companyID, client.ID)
		if err != nil {
			return err
		}
		if active != nil {
			result.ActiveTicket = &BotTicketContext{TicketID: active.ID, TicketNumber: active.TicketNumber,
				Status: active.Status, EscalationLevel: active.EscalationLevel, CreatedAt: active.CreatedAt}
		}
		pending, err := repo.PendingRatingForClient(ctx, companyID, client.ID)
		if err != nil {
			return err
		}
		if pending != nil && pending.ClosedAt != nil {
			result.PendingRating = &BotPendingRating{TicketID: pending.ID, TicketNumber: pending.TicketNumber, ClosedAt: *pending.ClosedAt}
		}
		return nil
	})
	if err != nil {
		return BotClientContext{}, err
	}
	s.log.Debug("bot client context loaded", "request_id", requestctx.RequestID(ctx), "company_id", companyID, "known", result.ClientID != nil)
	return result, nil
}

func scheduleEvent(raw []byte) (map[string]any, error) {
	var days []map[string]any
	if err := json.Unmarshal(raw, &days); err != nil {
		return nil, err
	}
	timezone := "Europe/Moscow"
	if len(days) > 0 {
		if value, ok := days[0]["timezone"].(string); ok {
			timezone = value
		}
	}
	if len(days) != 7 {
		return nil, errors.New("tickets: incomplete schedule snapshot")
	}
	for _, day := range days {
		delete(day, "timezone")
		for _, field := range []string{"start_time", "end_time"} {
			if value, ok := day[field].(string); ok && len(value) == 8 && value[5:] == ":00" {
				day[field] = value[:5]
			}
		}
	}
	return map[string]any{"timezone": timezone, "days": days}, nil
}

func (s *Service) ReopenBotTicket(ctx context.Context, companyID, ticketID uuid.UUID) (BotTicketResult, error) {
	defer dispatch.Wake()
	if companyID == uuid.Nil || ticketID == uuid.Nil {
		return BotTicketResult{}, ErrValidation
	}
	var result BotTicketResult
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		ticket, err := repo.LockTicket(ctx, companyID, ticketID)
		if err != nil {
			return err
		}
		if ticket.Status != "closed" {
			return ErrReopenNotAllowed
		}
		now := s.now()
		if err := repo.SaveReopen(ctx, ticket, now); err != nil {
			return err
		}
		if err := repo.AddStatusChange(ctx, StatusChange{TicketID: ticketID, OldStatus: "closed", NewStatus: "new", Trigger: "client_reopen", CreatedAt: now}); err != nil {
			return err
		}
		ticket.Status, ticket.EscalationLevel, ticket.AssignedOperatorID = "new", "l1", nil
		ticket.CurrentCycleNumber++
		result = BotTicketResult{TicketID: ticket.ID, TicketNumber: ticket.TicketNumber, Status: "new", EscalationLevel: "l1"}
		if err := s.emit(ctx, repo, ticket, "ticket.status_changed", "analytics.ticket.status_changed", now, map[string]any{
			"ticket_id": ticket.ID, "old_status": "closed", "new_status": "new", "trigger_type": "client_reopen", "changed_by_user_id": nil,
			"escalation_level": "l1", "assigned_operator_id": nil, "changed_at": now,
		}); err != nil {
			return err
		}
		return s.emit(ctx, repo, ticket, "ticket.status_changed", "bot."+companyID.String()+".ticket.status_changed", now, map[string]any{
			"ticket_id": ticket.ID, "ticket_number": ticket.TicketNumber, "telegram_chat_id": ticket.Client.TelegramChatID,
			"old_status": "closed", "new_status": "new", "trigger_type": "client_reopen",
		})
	})
	if err != nil {
		return BotTicketResult{}, err
	}
	s.log.Info("bot ticket reopened", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID)
	return result, nil
}

// CreateForClient uses the caller's transaction for the ticket, snapshots and outbox.
func (s *Service) CreateForClient(ctx context.Context, companyID, clientID uuid.UUID) (BotTicketResult, error) {
	var result BotTicketResult
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		return s.createClientTicket(ctx, repo, companyID, Client{ID: clientID}, &result)
	})
	return result, err
}
func (s *Service) createClientTicket(ctx context.Context, repo Repository, companyID uuid.UUID, client Client, result *BotTicketResult) error {
	active, err := repo.ActiveForClient(ctx, companyID, client.ID)
	if err != nil {
		return err
	}
	if active != nil {
		return &ClientActiveError{TicketID: active.ID, TicketNumber: active.TicketNumber, Status: active.Status}
	}
	settings, err := repo.CreateSettings(ctx, companyID)
	if err != nil {
		return err
	}
	now := s.now()
	ticket := Ticket{ID: uuid.New(), CompanyID: companyID, ClientID: client.ID, Client: client, SLAPolicyID: settings.PolicyID,
		Status: "new", EscalationLevel: "l1", CurrentCycleNumber: 1, CreatedAt: now, UpdatedAt: now}
	ticket, err = repo.CreateBotTicket(ctx, ticket, settings)
	if err != nil {
		return err
	}
	*result = BotTicketResult{TicketID: ticket.ID, TicketNumber: ticket.TicketNumber, Status: "new", EscalationLevel: "l1", CreatedAt: &now}
	schedule, err := scheduleEvent(settings.Schedule)
	if err != nil {
		return err
	}
	if err := s.emit(ctx, repo, ticket, "ticket.created", "analytics.ticket.created", now, map[string]any{
		"ticket_id": ticket.ID, "ticket_number": ticket.TicketNumber, "client_id": client.ID, "status": "new", "escalation_level": "l1", "created_at": now,
		"sla_policy": map[string]any{"policy_id": settings.PolicyID, "version": settings.PolicyVersion,
			"l1": map[string]any{"frt_limit_minutes": settings.FRTL1, "ttr_limit_minutes": settings.TTRL1, "art_limit_minutes": settings.ARTL1},
			"l2": map[string]any{"frt_limit_minutes": settings.FRTL2, "ttr_limit_minutes": settings.TTRL2, "art_limit_minutes": settings.ARTL2}},
		"schedule": schedule,
	}); err != nil {
		return err
	}
	return nil
}
