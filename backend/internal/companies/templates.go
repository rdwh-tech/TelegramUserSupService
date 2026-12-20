package companies

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
)

var (
	ErrTaken    = errors.New("title already exists")
	ErrVersion  = errors.New("template changed")
	ErrArchived = errors.New("template archived")
	ErrMismatch = errors.New("idempotency key reused")
)

type Template struct {
	ID        uuid.UUID `json:"id"`
	Title     string    `json:"title"`
	Category  string    `json:"category"`
	Source    string    `json:"source"`
	Version   int       `json:"version"`
	Archived  bool      `json:"archived"`
	UpdatedAt time.Time `json:"updatedAt"`
}
type Draft struct {
	Source  string   `json:"source"`
	Missing []string `json:"missing"`
	Version int      `json:"version"`
}
type Variables struct {
	Name, Company string
	Number        int64
}
type TemplateStore interface {
	List(string, string, bool) ([]Template, error)
	Find(uuid.UUID) (Template, error)
	Save(Template, uuid.UUID) (Template, error)
	Variables(uuid.UUID, uuid.UUID) (Variables, error)
	Reserve(string, string, Template) (Template, bool, error)
}
type TemplateRepository interface {
	Templates(context.Context, uuid.UUID, func(TemplateStore) error) error
}
type Templates struct{ repo TemplateRepository }

func NewTemplates(repo TemplateRepository) *Templates { return &Templates{repo} }
func validateTemplate(t *Template) error {
	t.Title = strings.TrimSpace(t.Title)
	t.Category = strings.TrimSpace(t.Category)
	t.Source = strings.TrimSpace(strings.ReplaceAll(t.Source, "\r\n", "\n"))
	if t.Title == "" || t.Category == "" || t.Source == "" || utf8.RuneCountInString(t.Title) > 100 || utf8.RuneCountInString(t.Category) > 60 {
		return ErrSettingsValidation
	}
	sample, _, e := richtext.Render(t.Source, "A", "B", 1)
	if e != nil {
		return e
	}
	_, e = richtext.Parse(sample, "md1", 4000)
	return e
}
func (s *Templates) List(ctx context.Context, p auth.Principal, q, category string, archived bool) ([]Template, error) {
	co, e := companyFor(p, archived)
	if e != nil {
		return nil, e
	}
	if utf8.RuneCountInString(q) > 100 || utf8.RuneCountInString(category) > 60 {
		return nil, ErrSettingsValidation
	}
	var result []Template
	e = s.repo.Templates(ctx, co, func(r TemplateStore) error { var err error; result, err = r.List(q, category, archived); return err })
	return result, e
}
func (s *Templates) Create(ctx context.Context, p auth.Principal, key uuid.UUID, t Template) (Template, error) {
	co, e := companyFor(p, true)
	if e != nil {
		return Template{}, e
	}
	if key == uuid.Nil {
		return Template{}, ErrSettingsValidation
	}
	if e = validateTemplate(&t); e != nil {
		return Template{}, e
	}
	data, e := json.Marshal([]string{t.Title, t.Category, t.Source})
	if e != nil {
		return Template{}, e
	}
	hash := fmt.Sprintf("%x", sha256.Sum256(data))
	t.ID = uuid.New()
	t.Version = 1
	t.UpdatedAt = time.Now().UTC().Truncate(time.Microsecond)
	e = s.repo.Templates(ctx, co, func(r TemplateStore) error {
		saved, fresh, err := r.Reserve(p.User.ID.String()+":"+key.String(), hash, t)
		if err != nil {
			return err
		}
		if !fresh {
			t = saved
			return nil
		}
		t, err = r.Save(t, p.User.ID)
		return err
	})
	return t, e
}
func (s *Templates) Replace(ctx context.Context, p auth.Principal, t Template) (Template, error) {
	co, e := companyFor(p, true)
	if e != nil {
		return Template{}, e
	}
	if t.ID == uuid.Nil || t.Version < 1 {
		return Template{}, ErrSettingsValidation
	}
	if e = validateTemplate(&t); e != nil {
		return Template{}, e
	}
	t.UpdatedAt = time.Now().UTC().Truncate(time.Microsecond)
	e = s.repo.Templates(ctx, co, func(r TemplateStore) error {
		current, err := r.Find(t.ID)
		if err != nil {
			return err
		}
		if current.Version != t.Version {
			return ErrVersion
		}
		t.Version++
		t, err = r.Save(t, p.User.ID)
		return err
	})
	return t, e
}
func (s *Templates) Render(ctx context.Context, p auth.Principal, ticket, id uuid.UUID, version int) (Draft, error) {
	co, e := companyFor(p, false)
	if e != nil || p.User.Role != auth.RoleOperatorL1 && p.User.Role != auth.RoleOperatorL2 {
		return Draft{}, auth.ErrAccessDenied
	}
	if version < 1 {
		return Draft{}, ErrSettingsValidation
	}
	d := Draft{Version: version}
	e = s.repo.Templates(ctx, co, func(r TemplateStore) error {
		v, err := r.Variables(ticket, p.User.ID)
		if err != nil {
			return err
		}
		t, err := r.Find(id)
		if err != nil {
			return err
		}
		if t.Archived {
			return ErrArchived
		}
		if version != t.Version {
			return ErrVersion
		}
		d.Source, d.Missing, err = richtext.Render(t.Source, v.Name, v.Company, v.Number)
		return err
	})
	return d, e
}
func Preview(p auth.Principal, source, target string) (richtext.Document, error) {
	if _, e := companyFor(p, false); e != nil {
		return richtext.Document{}, e
	}
	limit := map[string]int{"message": 4000, "welcome": 4000, "faq": 10000, "broadcast": 20000}[target]
	if limit == 0 || strings.TrimSpace(source) == "" {
		return richtext.Document{}, ErrSettingsValidation
	}
	return richtext.Parse(source, "md1", limit)
}
