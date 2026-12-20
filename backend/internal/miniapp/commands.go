package miniapp

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	"gorm.io/datatypes"
	"gorm.io/gorm"
)

type Command struct {
	Key, ID uuid.UUID
	Cycle   int
}
type apply func(*gorm.DB, Ticket) (any, error)

// Lock in the same order as bot and dispatch. Check ownership before replay,
// and compare the cycle only when applying a new operation.
func (s *Service) command(ctx context.Context, p ClientPrincipal, c Command, action string, payload any, fn apply) (json.RawMessage, bool, error) {
	data, e := json.Marshal([]any{action, c.ID, c.Cycle, payload})
	if e != nil {
		return nil, false, e
	}
	hash := fmt.Sprintf("%x", sha256.Sum256(data))
	op, key := "mini."+action, p.ClientID.String()+":"+c.Key.String()
	var out json.RawMessage
	var replay bool
	err := database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error {
		if err := dispatch.Lock(tx, p.CompanyID); err != nil {
			return err
		}
		var t Ticket
		if action != "create" {
			var err error
			t, err = lookup(tx, p, c.ID, "FOR UPDATE OF t")
			if err != nil {
				return err
			}
		}
		var saved models.IdempotencyRecord
		res := tx.Where("company_id=? AND operation=? AND key=?", p.CompanyID, op, key).Limit(1).Find(&saved)
		if res.Error != nil {
			return res.Error
		}
		if res.RowsAffected != 0 {
			if saved.RequestHash != hash {
				return Mismatch
			}
			out = json.RawMessage(saved.ResponseBody)
			replay = true
			return nil
		}
		if t.Cycle != c.Cycle {
			return Stale
		}
		result, err := fn(tx, t)
		if err != nil {
			return err
		}
		body, err := json.Marshal(result)
		if err != nil {
			return err
		}
		status := 201
		if action == "reopen" {
			status = 200
		}
		resource := c.ID
		if ticket, ok := result.(Ticket); ok {
			resource = ticket.ID
		}
		record := models.IdempotencyRecord{CompanyID: p.CompanyID, Operation: op, Key: key, RequestHash: hash, ResponseStatus: status, ResponseBody: datatypes.JSON(body), ResourceID: &resource}
		if err = tx.Create(&record).Error; err != nil {
			return err
		}
		out = body
		return nil
	})
	if err == nil && !replay && (action == "create" || action == "reopen") {
		dispatch.Wake()
	}
	return out, replay, err
}
func (s *Service) Open(ctx context.Context, p ClientPrincipal, c Command, reopen bool) (json.RawMessage, error) {
	action := "create"
	if reopen {
		action = "reopen"
	}
	out, _, err := s.command(ctx, p, c, action, nil, func(tx *gorm.DB, t Ticket) (any, error) {
		repo, e := tickets.NewPostgresRepository(tx, nil)
		if e != nil {
			return nil, e
		}
		svc, e := tickets.NewService(repo, nil)
		if e != nil {
			return nil, e
		}
		var result tickets.BotTicketResult
		if reopen {
			if !t.CanReopen {
				return nil, NoReopen
			}
			result, e = svc.ReopenBotTicket(ctx, p.CompanyID, c.ID)
		} else {
			result, e = svc.CreateForClient(ctx, p.CompanyID, p.ClientID)
		}
		if errors.Is(e, tickets.ErrClientActive) {
			return nil, Active
		}
		if errors.Is(e, tickets.ErrReopenNotAllowed) {
			return nil, NoReopen
		}
		if e != nil {
			return nil, e
		}
		return lookup(tx, p, result.TicketID, "")
	})
	return out, err
}
func (s *Service) Rate(ctx context.Context, p ClientPrincipal, c Command, score int) (json.RawMessage, error) {
	if score < 1 || score > 5 {
		return nil, Invalid
	}
	out, _, err := s.command(ctx, p, c, "rating", score, func(tx *gorm.DB, t Ticket) (any, error) {
		if t.Status != "closed" {
			return nil, Invalid
		}
		if !t.CanRate {
			return nil, AlreadyRated
		}
		repo, e := messages.NewPostgresRepository(tx, nil)
		if e != nil {
			return nil, e
		}
		svc, e := messages.NewService(repo, nil)
		if e != nil {
			return nil, e
		}
		rating, e := svc.Rate(ctx, p.CompanyID, c.ID, score, nil)
		return map[string]any{"score": score, "ratedAt": rating.RatedAt}, e
	})
	return out, err
}
