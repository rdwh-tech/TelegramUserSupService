package dispatch

import (
	"context"
	"github.com/google/uuid"
	"gorm.io/gorm"
	"time"
)

func (x *transaction) resolve(o Offer, outcome, reason string) error {
	at := x.now
	if outcome == "expired" {
		at = o.ExpiresAt
	}
	if err := x.db.Exec("UPDATE ticket_offers SET outcome=?,reason=?,resolved_at=? WHERE company_id=? AND id=? AND outcome IS NULL", outcome, reason, at, x.co, o.ID).Error; err != nil {
		return err
	}
	if err := x.db.Exec(`UPDATE operator_presence SET skips_used=CASE WHEN ?='accepted' THEN 0 WHEN ? IN ('skipped','expired') THEN least(skips_used+1,2) ELSE skips_used END,
 availability=CASE WHEN ?='expired' THEN 'break' ELSE availability END WHERE company_id=? AND operator_id=?`, outcome, outcome, outcome, x.co, o.OperatorID).Error; err != nil {
		return err
	}
	if err := x.touch(o.OperatorID); err != nil {
		return err
	}
	if err := x.queue(o); err != nil {
		return err
	}
	return x.emit("analytics.dispatch.offer_resolved", "ticket", o.TicketID, map[string]any{"offer_id": o.ID, "ticket_id": o.TicketID, "operator_id": o.OperatorID, "level": o.Level, "cycle_number": o.CycleNumber, "queued_at": o.QueuedAt, "offered_at": o.OfferedAt, "resolved_at": at, "outcome": outcome, "reason": reason})
}
func (x *transaction) cancel(id uuid.UUID, reason string) error {
	offers, err := x.offers(id)
	if err != nil {
		return err
	}
	for _, o := range offers {
		outcome := "cancelled"
		if reason == "unavailable" && o.CanSkip {
			outcome = "skipped"
		}
		if err = x.resolve(o, outcome, reason); err != nil {
			return err
		}
	}
	return nil
}
func (x *transaction) offline(id uuid.UUID, reason string) error {
	if err := x.cancel(id, reason); err != nil {
		return err
	}
	res := x.db.Exec(`UPDATE operator_presence SET last_seen_at=NULL, availability=CASE WHEN ?='staff_change' THEN 'off_shift' WHEN availability='available' THEN 'break' ELSE availability END WHERE company_id=? AND operator_id=? AND (last_seen_at IS NOT NULL OR availability<>'off_shift')`, reason, x.co, id)
	if res.Error != nil || res.RowsAffected == 0 {
		return res.Error
	}
	return x.touch(id)
}
func (x *transaction) sweep() error {
	offers, err := x.offers(uuid.Nil)
	if err != nil {
		return err
	}
	for _, o := range offers {
		if !x.now.Before(o.ExpiresAt) {
			if err = x.resolve(o, "expired", "timeout"); err != nil {
				return err
			}
			continue
		}
		var valid bool
		if err = x.db.Raw(`SELECT EXISTS(SELECT 1 FROM tickets WHERE id=? AND company_id=? AND current_cycle_number=? AND escalation_level=? AND queued_at=? AND assigned_operator_id IS NULL)`, o.TicketID, x.co, o.CycleNumber, o.Level, o.QueuedAt).Scan(&valid).Error; err != nil {
			return err
		}
		if !valid {
			if err = x.resolve(o, "cancelled", "invalidated"); err != nil {
				return err
			}
		}
	}
	var stale []struct{ OperatorID uuid.UUID }
	if err = x.db.Raw("SELECT operator_id FROM operator_presence WHERE company_id=? AND last_seen_at<=? ORDER BY operator_id", x.co, x.now.Add(-45*time.Second)).Scan(&stale).Error; err != nil {
		return err
	}
	for _, row := range stale {
		if err = x.offline(row.OperatorID, "unavailable"); err != nil {
			return err
		}
	}
	return nil
}

func (s *Service) Settings(ctx context.Context, a Actor, mode string, version int64) (Settings, error) {
	var out Settings
	role := "any"
	if mode != "" {
		role = "admin"
		if mode != "auto" && mode != "manual" || version < 1 {
			return out, Invalid
		}
	}
	err := s.run(ctx, a, role, func(x *transaction) error {
		out = x.settings
		if mode == "" {
			return nil
		}
		if version != out.Version {
			return Conflict
		}
		if mode == out.Mode {
			return nil
		}
		if err := x.cancel(uuid.Nil, "mode_change"); err != nil {
			return err
		}
		out.Mode = mode
		out.Version++
		if err := x.db.Exec("UPDATE companies SET dispatch_mode=?,dispatch_version=? WHERE id=?", mode, out.Version, x.co).Error; err != nil {
			return err
		}
		return x.emit("realtime.dispatch.mode_changed", "company", x.co, map[string]any{"version": out.Version})
	})
	if err == nil && mode != "" {
		Wake()
	}
	return out, err
}
func (s *Service) Operators(ctx context.Context, a Actor) ([]Presence, error) {
	var out []Presence
	err := s.run(ctx, a, "admin", func(x *transaction) error { var err error; out, err = x.presence(uuid.Nil); return err })
	return out, err
}
func (s *Service) Desk(ctx context.Context, a Actor, heartbeat bool, availability string, version int64) (Desk, error) {
	var out Desk
	err := s.run(ctx, a, "operator", func(x *transaction) error {
		if err := x.db.Exec("INSERT INTO operator_presence(company_id,operator_id) VALUES(?,?) ON CONFLICT DO NOTHING", x.co, a.ID).Error; err != nil {
			return err
		}
		rows, err := x.presence(a.ID)
		if err != nil {
			return err
		}
		if len(rows) != 1 {
			return Denied
		}
		p := rows[0]
		if availability != "" {
			switch availability {
			case "available", "off_shift", "break", "lunch":
			default:
				return Invalid
			}
			if version != p.Version {
				return Conflict
			}
			if availability != p.Availability {
				if availability != "available" {
					if err = x.cancel(a.ID, "unavailable"); err != nil {
						return err
					}
				}
				if err = x.db.Exec("UPDATE operator_presence SET availability=? WHERE company_id=? AND operator_id=?", availability, x.co, a.ID).Error; err != nil {
					return err
				}
				if err = x.touch(a.ID); err != nil {
					return err
				}
			}
		}
		if heartbeat || availability != "" {
			if err = x.db.Exec("UPDATE operator_presence SET last_seen_at=? WHERE company_id=? AND operator_id=?", x.now, x.co, a.ID).Error; err != nil {
				return err
			}
			if !p.Online {
				if err = x.touch(a.ID); err != nil {
					return err
				}
			}
		}
		rows, err = x.presence(a.ID)
		if err != nil {
			return err
		}
		out = Desk{ServerTime: x.now, Settings: x.settings, Presence: rows[0]}
		offers, err := x.offers(a.ID)
		if err != nil {
			return err
		}
		if len(offers) > 0 {
			out.Offer = &offers[0]
		}
		return nil
	})
	if err == nil && availability != "" {
		Wake()
	}
	return out, err
}
func StaffChanged(db *gorm.DB, co, id uuid.UUID) error {
	x, err := begin(db, co, nil)
	if err != nil {
		return err
	}
	return x.offline(id, "staff_change")
}

// Logout runs inside the existing auth transaction after session revocation.
func Logout(db *gorm.DB, session uuid.UUID) error {
	var row struct{ CompanyID, UserID uuid.UUID }
	res := db.Raw(`SELECT u.company_id,s.user_id FROM user_sessions s JOIN users u ON u.id=s.user_id WHERE s.id=? AND u.company_id IS NOT NULL AND u.role IN ('operator_l1','operator_l2')`, session).Scan(&row)
	if res.Error != nil || res.RowsAffected == 0 {
		return res.Error
	}
	if err := Lock(db, row.CompanyID); err != nil {
		return err
	}
	var remaining bool
	if err := db.Raw("SELECT EXISTS(SELECT 1 FROM user_sessions WHERE user_id=? AND NOT is_revoked AND expires_at>clock_timestamp())", row.UserID).Scan(&remaining).Error; err != nil || remaining {
		return err
	}
	if err := db.Exec("SET LOCAL ROLE support_api_svc").Error; err != nil {
		return err
	}
	if err := db.Exec("SELECT set_config('app.current_company_id',?,true)", row.CompanyID.String()).Error; err != nil {
		return err
	}
	x, err := begin(db, row.CompanyID, nil)
	if err != nil {
		return err
	}
	if err = x.sweep(); err != nil {
		return err
	}
	if err = x.offline(row.UserID, "unavailable"); err != nil {
		return err
	}
	return db.Exec("SET LOCAL ROLE auth_api_svc").Error
}
