package miniapp

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/datatypes"
	"gorm.io/gorm"
	"time"
)

type Ticket struct {
	ID           uuid.UUID `json:"id"`
	TicketNumber int64     `json:"ticketNumber"`
	Status       string    `json:"status"`
	Level        string    `json:"level"`
	Cycle        int       `json:"cycle"`
	Assigned     bool      `json:"assigned"`
	CanRate      bool      `json:"canRate"`
	CanReopen    bool      `json:"canReopen"`
	CreatedAt    time.Time `json:"createdAt"`
}

const projection = `SELECT t.id,t.ticket_number,t.status,t.escalation_level AS level,t.current_cycle_number AS cycle,t.created_at,
 t.assigned_operator_id IS NOT NULL AS assigned,
 t.status='closed' AND NOT EXISTS(SELECT 1 FROM ticket_ratings WHERE ticket_id=t.id) AS can_rate,
 t.status='closed' AND NOT EXISTS(SELECT 1 FROM tickets a WHERE a.company_id=t.company_id AND a.client_id=t.client_id AND a.status<>'closed')
 AND t.id=(SELECT l.id FROM tickets l WHERE l.company_id=t.company_id AND l.client_id=t.client_id AND l.status='closed' ORDER BY closed_at DESC,id DESC LIMIT 1) AS can_reopen
 FROM tickets t WHERE t.company_id=? AND t.client_id=? `

func lookup(db *gorm.DB, p ClientPrincipal, id uuid.UUID, lock string) (Ticket, error) {
	var t Ticket
	res := db.Raw(projection+" AND t.id=? "+lock, p.CompanyID, p.ClientID, id).Scan(&t)
	if res.Error != nil {
		return t, res.Error
	}
	if t.ID == uuid.Nil {
		return t, NotFound
	}
	return t, nil
}
func (s *Service) Ticket(ctx context.Context, p ClientPrincipal, id uuid.UUID) (t Ticket, err error) {
	err = database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error { var e error; t, e = lookup(tx, p, id, ""); return e })
	return
}

type Rich struct {
	Text     string         `json:"text"`
	Entities datatypes.JSON `json:"entities"`
}
type Home struct {
	CompanyName string     `json:"companyName"`
	Welcome     Rich       `json:"welcome"`
	Active      *Ticket    `json:"active"`
	LastClosed  *Ticket    `json:"lastClosed"`
	Pending     *uuid.UUID `json:"pendingRatingId"`
}

func (s *Service) Home(ctx context.Context, p ClientPrincipal) (out Home, err error) {
	err = database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error {
		var company struct {
			Name, WelcomeMessage string
			WelcomeEntities      datatypes.JSON
		}
		if e := tx.Raw("SELECT c.name,b.welcome_message,b.welcome_entities FROM companies c JOIN bot_configs b ON c.id=b.company_id WHERE c.id=?", p.CompanyID).Scan(&company).Error; e != nil {
			return e
		}
		out.CompanyName = company.Name
		out.Welcome = Rich{company.WelcomeMessage, company.WelcomeEntities}
		var rows []Ticket
		// Keep active, last closed and most recent pending rating in one statement.
		if e := tx.Raw(projection+` AND (t.status<>'closed' OR t.id IN (
 SELECT DISTINCT ON (r.ticket_id IS NULL) x.id FROM tickets x LEFT JOIN ticket_ratings r ON r.ticket_id=x.id
 WHERE x.company_id=? AND x.client_id=? AND x.status='closed'
 ORDER BY (r.ticket_id IS NULL),x.closed_at DESC,x.id DESC)) ORDER BY t.closed_at DESC,t.id DESC`, p.CompanyID, p.ClientID, p.CompanyID, p.ClientID).Scan(&rows).Error; e != nil {
			return e
		}
		for i := range rows {
			t := &rows[i]
			if t.Status != "closed" {
				out.Active = t
				continue
			}
			if out.LastClosed == nil {
				out.LastClosed = t
			}
			if t.CanRate {
				out.Pending = &t.ID
			}
		}
		return nil
	})
	return
}

type FAQ struct {
	ID       uuid.UUID `json:"id"`
	Question string    `json:"question"`
	Answer   Rich      `json:"answer"`
}

func (s *Service) FAQ(ctx context.Context, p ClientPrincipal) ([]FAQ, error) {
	out := []FAQ{}
	var rows []models.CompanyFAQ
	err := database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error {
		return tx.Where("company_id=? AND is_active", p.CompanyID).Order("sort_order,id").Find(&rows).Error
	})
	for _, r := range rows {
		out = append(out, FAQ{r.ID, r.Question, Rich{r.Answer, r.Entities}})
	}
	return out, err
}

type position struct {
	ID          uuid.UUID `json:"id"`
	PublishedAt time.Time `json:"publishedAt"`
}
type announcement struct {
	position
	Body Rich `json:"body"`
}
type Feed struct {
	Items []announcement `json:"items"`
	Next  *string        `json:"nextCursor"`
}

func (s *Service) Feed(ctx context.Context, p ClientPrincipal, limit int, cursor string) (Feed, error) {
	out := Feed{Items: []announcement{}}
	var pos position
	if cursor != "" {
		b, e := base64.RawURLEncoding.DecodeString(cursor)
		if e != nil || json.Unmarshal(b, &pos) != nil || pos.ID == uuid.Nil || pos.PublishedAt.IsZero() {
			return out, Invalid
		}
	}
	err := database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error {
		q := tx.Table("broadcast_campaigns b").Select("b.id,b.message_text,b.entities,b.completed_at").Joins("JOIN broadcast_recipients r ON r.company_id=b.company_id AND r.campaign_id=b.id").Where("b.company_id=? AND r.client_id=? AND b.status='completed' AND b.completed_at IS NOT NULL", p.CompanyID, p.ClientID)
		if cursor != "" {
			q = q.Where("(b.completed_at,b.id)<(?,?)", pos.PublishedAt, pos.ID)
		}
		var rows []models.BroadcastCampaign
		if e := q.Order("b.completed_at DESC,b.id DESC").Limit(limit + 1).Scan(&rows).Error; e != nil {
			return e
		}
		for i, r := range rows {
			if i == limit {
				b, e := json.Marshal(out.Items[i-1].position)
				if e != nil {
					return e
				}
				next := base64.RawURLEncoding.EncodeToString(b)
				out.Next = &next
				break
			}
			out.Items = append(out.Items, announcement{position{r.ID, *r.CompletedAt}, Rich{r.MessageText, r.Entities}})
		}
		return nil
	})
	return out, err
}
