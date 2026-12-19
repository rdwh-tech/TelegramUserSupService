//go:build integration

package companies

import (
	"context"
	"errors"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"testing"
)

func TestTemplateLifecycle(t *testing.T) {
	db := settingsTestDB(t)
	co, other, user := uuid.New(), uuid.New(), uuid.New()
	if e := db.Exec("INSERT INTO companies(id,name) VALUES (?, 'Support'),(?, 'Other')", co, other).Error; e != nil {
		t.Fatal(e)
	}
	if e := db.Exec("INSERT INTO users(id,company_id,login,password_hash,full_name,role) VALUES(?,?,'admin','unused','Admin','admin')", user, co).Error; e != nil {
		t.Fatal(e)
	}
	repo, e := NewPostgresRepository(db, nil)
	if e != nil {
		t.Fatal(e)
	}
	svc := NewTemplates(repo)
	p := auth.Principal{User: auth.User{ID: user, CompanyID: &co, Role: auth.RoleAdmin}}
	key := uuid.New()
	input := Template{Title: "Help", Category: "FAQ", Source: "**{{greeting}}**"}
	ctx := context.Background()
	saved, e := svc.Create(ctx, p, key, input)
	if e != nil || saved.Version != 1 {
		t.Fatal(saved, e)
	}
	replay, e := svc.Create(ctx, p, key, input)
	if e != nil || saved.ID != replay.ID {
		t.Fatal(replay, e)
	}
	if _, e = svc.Create(ctx, p, uuid.New(), input); !errors.Is(e, ErrTaken) {
		t.Fatal(e)
	}
	list, e := svc.List(ctx, p, "el", "FAQ", false)
	if e != nil || len(list) != 1 {
		t.Fatal(list, e)
	}
	saved.Archived = true
	updated, e := svc.Replace(ctx, p, saved)
	if e != nil || updated.Version != 2 || !updated.Archived {
		t.Fatal(updated, e)
	}
	if _, e = svc.Replace(ctx, p, saved); !errors.Is(e, ErrVersion) {
		t.Fatal(e)
	}
	active, err := svc.Create(ctx, p, uuid.New(), input)
	if err != nil {
		t.Fatal(err)
	}
	restore := updated
	restore.Archived = false
	if _, err := svc.Replace(ctx, p, restore); !errors.Is(err, ErrTaken) {
		t.Fatalf("restore over active title: %v", err)
	}
	start := make(chan struct{})
	results := make(chan error, 2)
	for _, text := range []string{"First", "Second"} {
		change := active
		change.Source = text
		go func(actor auth.Principal) {
			<-start
			_, err := svc.Replace(ctx, actor, change)
			results <- err
		}(p)
	}
	close(start)
	a, b := <-results, <-results
	if !(a == nil && errors.Is(b, ErrVersion) || b == nil && errors.Is(a, ErrVersion)) {
		t.Fatalf("expected one winner: %v, %v", a, b)
	}
	list, e = svc.List(ctx, p, "", "", false)
	if e != nil || len(list) != 1 || list[0].Version != 2 {
		t.Fatal(list, e)
	}
	restore.Title = "Restored"
	if restored, err := svc.Replace(ctx, p, restore); err != nil || restored.Archived || restored.Version != 3 {
		t.Fatal(restored, err)
	}
	p.User.CompanyID = &other
	list, e = svc.List(ctx, p, "", "", true)
	if e != nil || len(list) != 0 {
		t.Fatal(list, e)
	}
	if _, e = svc.Replace(ctx, p, updated); !errors.Is(e, ErrSettingsNotFound) {
		t.Fatal(e)
	}
	p.User.Role = auth.RoleOperatorL1
	if _, e = svc.Create(ctx, p, key, input); !errors.Is(e, auth.ErrAccessDenied) {
		t.Fatal(e)
	}
}

func TestTemplateTicketScope(t *testing.T) {
	db := settingsTestDB(t)
	co, user, operator, client, policy, schedule, ticket := uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New(), uuid.New()
	exec := func(sql string, args ...any) {
		t.Helper()
		if e := db.Exec(sql, args...).Error; e != nil {
			t.Fatal(e)
		}
	}
	exec("INSERT INTO companies(id,name) VALUES (?, 'Support')", co)
	exec("INSERT INTO users(id,company_id,login,password_hash,full_name,role) VALUES(?,?,'admin','unused','Admin','admin'),(?,?,'agent','unused','Agent','operator_l1')", user, co, operator, co)
	exec("INSERT INTO clients(id,company_id,telegram_user_id,telegram_chat_id,first_name) VALUES(?,?,12,12,'Alice')", client, co)
	exec("INSERT INTO company_sla_policies(id,company_id) VALUES(?,?)", policy, co)
	exec("INSERT INTO company_schedule_versions(id,company_id,version,schedule) VALUES(?,?,1,'[]')", schedule, co)
	exec("INSERT INTO tickets(id,company_id,client_id,sla_policy_id,schedule_version_id,status,escalation_level,assigned_operator_id) VALUES(?,?,?,?,?,'in_progress','l1',?)", ticket, co, client, policy, schedule, operator)
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		t.Fatal(err)
	}
	s := NewTemplates(repo)
	admin := auth.Principal{User: auth.User{ID: user, CompanyID: &co, Role: auth.RoleAdmin}}
	agent := auth.Principal{User: auth.User{ID: operator, CompanyID: &co, Role: auth.RoleOperatorL1}}
	ctx := context.Background()
	key := uuid.New()
	input := Template{Title: "Help", Category: "FAQ", Source: "{{first_name}} • {{company_name}}"}
	tpl, e := s.Create(ctx, admin, key, input)
	if e != nil {
		t.Fatal(e)
	}
	input.Source = "new"
	if _, e = s.Create(ctx, admin, key, input); !errors.Is(e, ErrMismatch) {
		t.Fatal(e)
	}
	if _, e = s.Render(ctx, admin, ticket, tpl.ID, 1); !errors.Is(e, auth.ErrAccessDenied) {
		t.Fatal(e)
	}
	if _, e = s.Render(ctx, agent, uuid.New(), tpl.ID, 1); !errors.Is(e, ErrSettingsNotFound) {
		t.Fatal(e)
	}
	if _, e = s.Render(ctx, agent, ticket, tpl.ID, 2); !errors.Is(e, ErrVersion) {
		t.Fatal(e)
	}
	draft, e := s.Render(ctx, agent, ticket, tpl.ID, 1)
	if e != nil || draft.Source != "Alice • Support" {
		t.Fatal(draft, e)
	}
	if _, err := s.Render(ctx, agent, ticket, uuid.New(), 1); !errors.Is(err, ErrSettingsNotFound) {
		t.Fatal(err)
	}
	other := agent
	other.User.ID = uuid.New()
	if _, err := s.Render(ctx, other, ticket, tpl.ID, 1); !errors.Is(err, ErrSettingsNotFound) {
		t.Fatal(err)
	}
	exec("UPDATE clients SET first_name=NULL WHERE id=?", client)
	agent.User.Role = auth.RoleOperatorL2
	missing, err := s.Render(ctx, agent, ticket, tpl.ID, 1)
	if err != nil || len(missing.Missing) != 1 || missing.Missing[0] != "first_name" || missing.Source != "{{first_name}} • Support" {
		t.Fatal(missing, err)
	}
	tpl.Archived = true
	if _, e = s.Replace(ctx, admin, tpl); e != nil {
		t.Fatal(e)
	}
	if _, e = s.Render(ctx, agent, ticket, tpl.ID, 2); !errors.Is(e, ErrArchived) {
		t.Fatal(e)
	}
}
