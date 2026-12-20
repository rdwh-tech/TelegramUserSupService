package dispatch

import (
	"context"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"gorm.io/gorm"
	"log/slog"
	"time"
)

var wake = make(chan struct{}, 1)

func Wake() {
	select {
	case wake <- struct{}{}:
	default:
	}
}

// Step commits at most one pair. Other API replicas serialize only for this company.
func (s *Service) Step(ctx context.Context, co uuid.UUID) (bool, error) {
	made := false
	err := database.WithinCompany(ctx, s.db, co, func(db *gorm.DB) error {
		x, err := begin(db, co, s.clock)
		if err != nil {
			return err
		}
		if err = x.sweep(); err != nil {
			return err
		}
		if x.settings.Mode != "auto" {
			return nil
		}
		var o Offer
		res := db.Raw(`SELECT t.id AS ticket_id,t.current_cycle_number AS cycle_number,t.escalation_level AS level,t.queued_at,p.operator_id
 FROM tickets t JOIN operator_presence p ON p.company_id=t.company_id
 JOIN users u ON u.id=p.operator_id AND u.company_id=p.company_id
 WHERE t.company_id=? AND t.queued_at IS NOT NULL AND t.queued_at<=? AND t.assigned_operator_id IS NULL
 AND NOT u.is_blocked AND u.role::text='operator_'||t.escalation_level::text
 AND p.availability='available' AND p.last_seen_at IS NOT NULL
 AND NOT EXISTS(SELECT 1 FROM tickets busy WHERE busy.company_id=t.company_id AND busy.assigned_operator_id=p.operator_id AND busy.status IN ('in_progress','waiting_client'))
 AND NOT EXISTS(SELECT 1 FROM ticket_offers o WHERE o.company_id=t.company_id AND o.outcome IS NULL AND (o.operator_id=p.operator_id OR o.ticket_id=t.id))
 AND NOT EXISTS(SELECT 1 FROM ticket_offers o WHERE o.company_id=t.company_id AND o.operator_id=p.operator_id AND o.ticket_id=t.id AND o.cycle_number=t.current_cycle_number AND o.level=t.escalation_level AND (o.outcome IN ('skipped','expired') OR o.reason='unavailable') AND o.resolved_at>?)
 ORDER BY t.queued_at,t.id,p.last_offered_at NULLS FIRST,p.operator_id LIMIT 1 FOR UPDATE OF u,p,t`, co, x.now, x.now.Add(-60*time.Second)).Scan(&o)
		if res.Error != nil || res.RowsAffected == 0 {
			return res.Error
		}
		if err = s.decisionTime(x); err != nil {
			return err
		}
		if err = db.Exec(`INSERT INTO ticket_offers(company_id,operator_id,ticket_id,cycle_number,level,queued_at,offered_at,expires_at) VALUES(?,?,?,?,?,?,?,?)`, co, o.OperatorID, o.TicketID, o.CycleNumber, o.Level, o.QueuedAt, x.now, x.now.Add(45*time.Second)).Error; err != nil {
			return err
		}
		if err = db.Exec("UPDATE operator_presence SET last_offered_at=? WHERE company_id=? AND operator_id=?", x.now, co, o.OperatorID).Error; err != nil {
			return err
		}
		if err = x.touch(o.OperatorID); err != nil {
			return err
		}
		made = true
		return x.queue(o)
	})
	return made && err == nil, err
}

func (s *Service) Run(ctx context.Context, log *slog.Logger) {
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
	for ctx.Err() == nil {
		started := time.Now()
		var companies []struct {
			ID      uuid.UUID
			Overdue float64
		}
		err := s.db.WithContext(ctx).Raw(`SELECT c.id,coalesce(greatest(0,extract(epoch from clock_timestamp()-min(o.expires_at))),0) overdue FROM companies c LEFT JOIN ticket_offers o ON o.company_id=c.id AND o.outcome IS NULL WHERE c.is_active GROUP BY c.id ORDER BY c.id`).Scan(&companies).Error
		if err != nil {
			log.Error("dispatch company scan failed", "error", err)
		}
		for _, c := range companies {
			for i := 0; i < 32 && ctx.Err() == nil; i++ {
				made, e := s.Step(ctx, c.ID)
				if e != nil {
					log.Error("dispatch step failed", "company_id", c.ID, "error", e)
				}
				if !made {
					break
				}
			}
			log.Debug("dispatch cycle", "company_id", c.ID, "oldest_overdue_seconds", c.Overdue, "cycle_ms", time.Since(started).Milliseconds())
		}
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		case <-wake:
		}
	}
}

// AssignmentChanged also handles manual assignment, escalation and closure.
func AssignmentChanged(db *gorm.DB, co, id uuid.UUID, taken bool) error {
	x, err := begin(db, co, nil)
	if err != nil {
		return err
	}
	if err = db.Exec(`INSERT INTO operator_presence(company_id,operator_id) VALUES(?,?) ON CONFLICT(company_id,operator_id) DO UPDATE SET skips_used=CASE WHEN ? THEN 0 ELSE operator_presence.skips_used END`, co, id, taken).Error; err != nil {
		return err
	}
	return x.touch(id)
}
