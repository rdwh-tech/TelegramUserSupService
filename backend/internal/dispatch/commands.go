package dispatch

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/datatypes"
	"gorm.io/gorm"
	"strings"
	"time"
	"unicode/utf8"
)

type Decision struct {
	OfferID   uuid.UUID `json:"offerId"`
	TicketID  uuid.UUID `json:"ticketId"`
	Outcome   string    `json:"outcome"`
	DecidedAt time.Time `json:"decidedAt"`
}
type Released struct {
	TicketID uuid.UUID `json:"ticketId"`
	QueuedAt time.Time `json:"queuedAt"`
}
type Transition func(context.Context, *gorm.DB, Actor, uuid.UUID, time.Time) error

func (s *Service) Bind(assign, release Transition) { s.assign = assign; s.release = release }

// The tenant advisory lock covers both replay detection and outcome persistence.
func (x *transaction) once(a Actor, key, resource uuid.UUID, action, detail string, out any, fn func() error) error {
	if key == uuid.Nil || resource == uuid.Nil {
		return Invalid
	}
	k := a.ID.String() + ":" + key.String()
	hash := fmt.Sprintf("%x", sha256.Sum256([]byte(action+":"+resource.String()+":"+detail)))
	var row models.IdempotencyRecord
	res := x.db.Where("company_id=? AND operation='dispatch' AND key=?", x.co, k).Limit(1).Find(&row)
	if res.Error != nil {
		return res.Error
	}
	if res.RowsAffected == 1 {
		if row.RequestHash != hash {
			return Fault("IDEMPOTENCY_CONFLICT")
		}
		return json.Unmarshal(row.ResponseBody, out)
	}
	if err := fn(); err != nil {
		return err
	}
	data, err := json.Marshal(out)
	if err != nil {
		return err
	}
	return x.db.Create(&models.IdempotencyRecord{CompanyID: x.co, Operation: "dispatch", Key: k, RequestHash: hash, ResponseStatus: 200, ResourceID: &resource, ResponseBody: datatypes.JSON(data)}).Error
}
func (s *Service) Decide(ctx context.Context, a Actor, key, id uuid.UUID, accept bool) (Decision, error) {
	var out Decision
	action := "skip"
	if accept {
		action = "accept"
	}
	err := s.run(ctx, a, "operator", func(x *transaction) error {
		return x.once(a, key, id, action, "", &out, func() error {
			var o Offer
			res := x.db.Raw("SELECT * FROM ticket_offers WHERE company_id=? AND operator_id=? AND id=? FOR UPDATE", x.co, a.ID, id).Scan(&o)
			if res.Error != nil {
				return res.Error
			}
			if res.RowsAffected != 1 {
				return NotFound
			}
			if o.Outcome == "expired" {
				return Fault("OFFER_EXPIRED")
			}
			if o.Outcome == "cancelled" && o.Reason == "unavailable" {
				return Fault("OPERATOR_UNAVAILABLE")
			}
			if o.Outcome != "" {
				return Fault("OFFER_RESOLVED")
			}
			if err := s.decisionTime(x); err != nil {
				return err
			}
			if !x.now.Before(o.ExpiresAt) {
				if err := x.resolve(o, "expired", "timeout"); err != nil {
					return err
				}
				return Fault("OFFER_EXPIRED")
			}
			rows, err := x.presence(a.ID)
			if err != nil {
				return err
			}
			if x.settings.Mode != "auto" || len(rows) != 1 || !rows[0].Online || rows[0].Availability != "available" || rows[0].ActiveTicketID != nil || rows[0].Level != o.Level {
				return Fault("OPERATOR_UNAVAILABLE")
			}
			outcome := "skipped"
			if accept {
				if err = s.assign(ctx, x.db, a, o.TicketID, x.now); err != nil {
					return fmt.Errorf("assign reserved ticket: %w", err)
				}
				outcome = "accepted"
			} else if rows[0].SkipsUsed >= 2 {
				return Fault("SKIP_LIMIT_REACHED")
			}
			out = Decision{id, o.TicketID, outcome, x.now}
			return x.resolve(o, outcome, action)
		})
	})
	if err == nil {
		Wake()
	}
	return out, err
}
func (s *Service) Release(ctx context.Context, a Actor, key, id, assignment uuid.UUID, reason string) (Released, error) {
	var out Released
	reason = strings.TrimSpace(reason)
	if assignment == uuid.Nil || reason == "" || utf8.RuneCountInString(reason) > 500 {
		return out, Invalid
	}
	err := s.run(ctx, a, "admin", func(x *transaction) error {
		return x.once(a, key, id, "release", assignment.String()+reason, &out, func() error {
			var ticket models.Ticket
			res := x.db.Raw("SELECT * FROM tickets WHERE id=? AND company_id=? FOR UPDATE", id, x.co).Scan(&ticket)
			if res.Error != nil {
				return res.Error
			}
			if res.RowsAffected == 0 {
				return NotFound
			}
			if ticket.AssignmentID == nil || *ticket.AssignmentID != assignment || ticket.AssignedOperatorID == nil {
				return Fault("ASSIGNMENT_CHANGED")
			}
			operator := *ticket.AssignedOperatorID
			if err := s.release(ctx, x.db, Actor{Company: x.co, ID: operator}, id, x.now); err != nil {
				return fmt.Errorf("release assignment: %w", err)
			}
			if err := x.touch(operator); err != nil {
				return err
			}
			details, err := json.Marshal(map[string]any{"assignmentId": assignment, "operatorId": operator, "reason": reason})
			if err != nil {
				return err
			}
			target, targetID := "ticket", id.String()
			out = Released{id, x.now}
			return x.db.Create(&models.AuditLog{CompanyID: &x.co, UserID: &a.ID, ActionType: models.AuditTicketReleased, TargetType: &target, TargetID: &targetID, Details: datatypes.JSON(details), CreatedAt: x.now}).Error
		})
	})
	if err == nil {
		Wake()
	}
	return out, err
}
