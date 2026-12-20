// Package dispatch manages operator presence and short-lived ticket reservations.
package dispatch

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/outbox"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
	"gorm.io/gorm"
)

type Actor struct {
	Company, ID uuid.UUID
	Role        string
}
type Settings struct {
	Mode            string `json:"mode"`
	Version         int64  `json:"version"`
	OfferSeconds    int    `json:"offerSeconds"`
	SkipLimit       int    `json:"skipLimit"`
	CooldownSeconds int    `json:"cooldownSeconds"`
	OfflineSeconds  int    `json:"offlineSeconds"`
}
type Presence struct {
	OperatorID     uuid.UUID  `json:"operatorId"`
	Level          string     `json:"level"`
	Availability   string     `json:"availability"`
	Online         bool       `json:"online"`
	ActiveTicketID *uuid.UUID `json:"activeTicketId"`
	SkipsUsed      int        `json:"skipsUsed"`
	Version        int64      `json:"version"`
	LastSeenAt     *time.Time `json:"lastSeenAt"`
}
type Offer struct {
	Invalidated  bool      `json:"-"`
	ID           uuid.UUID `json:"id"`
	TicketID     uuid.UUID `json:"ticketId"`
	TicketNumber int64     `json:"ticketNumber"`
	Level        string    `json:"level"`
	QueuedAt     time.Time `json:"queuedAt"`
	OfferedAt    time.Time `json:"offeredAt"`
	ExpiresAt    time.Time `json:"expiresAt"`
	CanSkip      bool      `json:"canSkip"`
	OperatorID   uuid.UUID `json:"-"`
	CycleNumber  int       `json:"-"`
	Outcome      string    `json:"-"`
	Reason       string    `json:"-"`
}
type Desk struct {
	ServerTime time.Time `json:"serverTime"`
	Settings   Settings  `json:"settings"`
	Presence   Presence  `json:"presence"`
	Offer      *Offer    `json:"offer"`
}
type Fault string

func (f Fault) Error() string { return string(f) }

const (
	Denied   Fault = "ACCESS_DENIED"
	NotFound Fault = "NOT_FOUND"
	Invalid  Fault = "VALIDATION_ERROR"
	Conflict Fault = "VERSION_CONFLICT"
	Auto     Fault = "AUTO_ASSIGNMENT_ENABLED"
)

type Service struct {
	assign, release Transition
	db              *gorm.DB
	clock           func() time.Time
}

func New(db *gorm.DB) *Service { return &Service{db: db} }

type transaction struct {
	db       *gorm.DB
	co       uuid.UUID
	now      time.Time
	settings Settings
	touched  map[uuid.UUID]bool
}

func Lock(db *gorm.DB, co uuid.UUID) error {
	return db.Exec("SELECT pg_advisory_xact_lock(hashtextextended('dispatch:' || ?::text,0))", co.String()).Error
}
func begin(db *gorm.DB, co uuid.UUID, clock func() time.Time) (*transaction, error) {
	if err := Lock(db, co); err != nil {
		return nil, err
	}
	return lockedTransaction(db, co, clock)
}
func lockedTransaction(db *gorm.DB, co uuid.UUID, clock func() time.Time) (*transaction, error) {
	x := &transaction{db: db, co: co, touched: map[uuid.UUID]bool{}}
	result := db.Raw("SELECT dispatch_mode AS mode,dispatch_version AS version,45 AS offer_seconds,2 AS skip_limit,60 AS cooldown_seconds,45 AS offline_seconds FROM companies WHERE id=? AND is_active", co).Scan(&x.settings)
	if result.Error != nil {
		return nil, result.Error
	}
	if result.RowsAffected != 1 {
		return nil, Denied
	}
	if clock != nil {
		x.now = clock().UTC()
	} else if err := db.Raw("SELECT clock_timestamp()").Row().Scan(&x.now); err != nil {
		return nil, err
	}
	x.now = x.now.UTC()
	return x, nil
}

// Read the decision timestamp after all contended rows have been locked.
func (s *Service) decisionTime(x *transaction) error {
	if s.clock != nil {
		x.now = s.clock().UTC()
		return nil
	}
	var now time.Time
	if err := x.db.Raw("SELECT clock_timestamp()").Row().Scan(&now); err != nil {
		return err
	}
	x.now = now.UTC()
	return nil
}
func (s *Service) run(ctx context.Context, a Actor, role string, fn func(*transaction) error) error {
	if a.Company == uuid.Nil || a.ID == uuid.Nil || (a.Role != "operator_l1" && a.Role != "operator_l2" && a.Role != "admin") || (role == "admin" && a.Role != "admin") || (role == "operator" && a.Role == "admin") {
		return Denied
	}
	var fault Fault
	err := database.WithinCompany(ctx, s.db, a.Company, func(db *gorm.DB) error {
		if err := Lock(db, a.Company); err != nil {
			return err
		}
		var ok bool
		if err := db.Raw("SELECT true FROM users WHERE company_id=? AND id=? AND role=? AND NOT is_blocked FOR UPDATE", a.Company, a.ID, a.Role).Scan(&ok).Error; err != nil {
			return err
		}
		if !ok {
			return Denied
		}
		x, err := lockedTransaction(db, a.Company, s.clock)
		if err != nil {
			return err
		}
		if err = x.sweep(); err != nil {
			return err
		}
		// Domain rejections must not undo an expiry observed under lock.
		if err = fn(x); err != nil {
			if f, yes := err.(Fault); yes {
				fault = f
				return nil
			}
			return err
		}
		return nil
	})
	if err == nil && fault != "" {
		return fault
	}
	return err
}
func (x *transaction) emit(key, aggregate string, id uuid.UUID, data any) error {
	body, err := json.Marshal(data)
	if err != nil {
		return err
	}
	ctx := x.db.Statement.Context
	cid, _ := uuid.Parse(requestctx.RequestID(ctx))
	store, err := outbox.NewStore(x.db)
	if err != nil {
		return err
	}
	_, kind, _ := strings.Cut(key, ".")
	_, err = store.Enqueue(ctx, x.db, outbox.Event{CompanyID: x.co, AggregateID: id, AggregateType: aggregate, EventType: kind, RoutingKey: key, CorrelationID: cid, Payload: body, OccurredAt: x.now})
	return err
}
func (x *transaction) touch(id uuid.UUID) error {
	if x.touched[id] {
		return nil
	}
	var version int64
	if err := x.db.Raw("INSERT INTO operator_presence(company_id,operator_id,version) VALUES(?,?,2) ON CONFLICT(company_id,operator_id) DO UPDATE SET version=operator_presence.version+1 RETURNING version", x.co, id).Row().Scan(&version); err != nil {
		return err
	}
	x.touched[id] = true
	return x.emit("realtime.dispatch.operator_changed", "dispatch_operator", id, map[string]any{"operator_id": id, "version": version})
}
func (x *transaction) queue(o Offer) error {
	return x.emit("realtime.dispatch.queue_changed", "ticket", o.TicketID, map[string]any{"ticket_id": o.TicketID, "level": o.Level})
}
func (x *transaction) presence(id uuid.UUID) ([]Presence, error) {
	rows := []Presence{}
	query := `SELECT u.id operator_id,right(u.role::text,2) AS level,coalesce(p.availability,'off_shift') availability,
 p.last_seen_at IS NOT NULL online,p.last_seen_at,coalesce(p.skips_used,0) skips_used,coalesce(p.version,1) version,t.id active_ticket_id
 FROM users u LEFT JOIN operator_presence p ON p.company_id=u.company_id AND p.operator_id=u.id
 LEFT JOIN tickets t ON t.company_id=u.company_id AND t.assigned_operator_id=u.id AND t.status IN ('in_progress','waiting_client')
 WHERE u.company_id=? AND NOT u.is_blocked AND u.role IN ('operator_l1','operator_l2')`
	args := []any{x.co}
	if id != uuid.Nil {
		query += " AND u.id=?"
		args = append(args, id)
	}
	err := x.db.Raw(query+" ORDER BY u.id", args...).Scan(&rows).Error
	return rows, err
}
func (x *transaction) offers(id uuid.UUID) ([]Offer, error) {
	var offers []Offer
	q := `SELECT o.*, t.ticket_number, p.skips_used < 2 AS can_skip,
    (t.current_cycle_number <> o.cycle_number OR t.escalation_level <> o.level
      OR t.queued_at IS DISTINCT FROM o.queued_at OR t.assigned_operator_id IS NOT NULL) AS invalidated
 FROM ticket_offers o
 JOIN tickets t ON t.id=o.ticket_id AND t.company_id=o.company_id
 JOIN operator_presence p ON p.company_id=o.company_id AND p.operator_id=o.operator_id
 WHERE o.company_id=? AND o.outcome IS NULL`
	args := []any{x.co}
	if id != uuid.Nil {
		q += " AND o.operator_id=?"
		args = append(args, id)
	}
	err := x.db.Raw(q+" ORDER BY o.operator_id FOR UPDATE OF o", args...).Scan(&offers).Error
	return offers, err
}
