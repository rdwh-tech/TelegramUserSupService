package companies

import (
	"context"
	"encoding/json"
	"errors"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/datatypes"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

type templateTx struct {
	db      *gorm.DB
	company uuid.UUID
}

func (r *PostgresRepository) Templates(ctx context.Context, company uuid.UUID, fn func(TemplateStore) error) error {
	return database.WithinCompany(ctx, r.db, company, func(db *gorm.DB) error { return fn(templateTx{db, company}) })
}
func (r templateTx) rows() *gorm.DB {
	return r.db.Table("reply_templates").Where("company_id=?", r.company)
}
func (r templateTx) List(q, category string, archived bool) ([]Template, error) {
	result := []Template{}
	query := r.rows().Where("archived=? AND strpos(lower(title),lower(?))>0", archived, q)
	if category != "" {
		query = query.Where("category=?", category)
	}
	err := query.Order("category,title,id").Find(&result).Error
	return result, err
}
func (r templateTx) Find(id uuid.UUID) (Template, error) {
	var t Template
	err := r.rows().Clauses(clause.Locking{Strength: "UPDATE"}).Where("id=?", id).Take(&t).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		err = ErrSettingsNotFound
	}
	return t, err
}
func (r templateTx) Variables(ticket, operator uuid.UUID) (Variables, error) {
	var v Variables
	res := r.db.Raw(`SELECT coalesce(c.first_name,'') AS name,co.name AS company,t.ticket_number AS number
 FROM tickets t JOIN companies co ON co.id=t.company_id JOIN clients c ON c.id=t.client_id AND c.company_id=t.company_id
 WHERE t.company_id=? AND t.id=? AND t.assigned_operator_id=? AND t.status IN ('in_progress','waiting_client') FOR SHARE OF t`, r.company, ticket, operator).Scan(&v)
	if res.Error == nil && res.RowsAffected == 0 {
		return v, ErrSettingsNotFound
	}
	return v, res.Error
}
func (r templateTx) Save(t Template, actor uuid.UUID) (Template, error) {
	values := map[string]any{"title": t.Title, "source": t.Source, "category": t.Category, "version": t.Version, "archived": t.Archived, "updated_by": actor, "updated_at": t.UpdatedAt}
	var res *gorm.DB
	if t.Version == 1 {
		values["id"] = t.ID
		values["company_id"] = r.company
		values["created_by"] = actor
		res = r.db.Table("reply_templates").Create(values)
	} else {
		res = r.rows().Where("id=? AND version=?", t.ID, t.Version-1).Updates(values)
	}
	var pg *pgconn.PgError
	if errors.As(res.Error, &pg) && pg.ConstraintName == "uq_live_template" {
		return Template{}, ErrTaken
	}
	if res.Error == nil && res.RowsAffected != 1 {
		return Template{}, ErrVersion
	}
	return t, res.Error
}

// Reserve the result before insertion. A duplicate waits for the winner to commit.
func (r templateTx) Reserve(key, hash string, t Template) (Template, bool, error) {
	data, e := json.Marshal(t)
	if e != nil {
		return Template{}, false, e
	}
	row := models.IdempotencyRecord{CompanyID: r.company, Operation: "create_reply_template", Key: key, ResourceID: &t.ID, RequestHash: hash, ResponseStatus: 201, ResponseBody: datatypes.JSON(data)}
	res := r.db.Clauses(clause.OnConflict{DoNothing: true}).Create(&row)
	if res.Error != nil || res.RowsAffected == 1 {
		return t, true, res.Error
	}
	var saved models.IdempotencyRecord
	if e = r.db.Where("company_id=? AND operation=? AND key=?", r.company, row.Operation, key).Take(&saved).Error; e != nil {
		return Template{}, false, e
	}
	if saved.RequestHash != hash {
		return Template{}, false, ErrMismatch
	}
	e = json.Unmarshal(saved.ResponseBody, &t)
	return t, false, e
}
