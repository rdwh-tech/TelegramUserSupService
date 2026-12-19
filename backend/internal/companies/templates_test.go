package companies

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/richtext"
)

func TestTemplateGuardsBeforeStorage(t *testing.T) {
	ctx := context.Background()
	id := uuid.New()
	admin := auth.Principal{User: auth.User{CompanyID: &id, Role: auth.RoleAdmin}}
	agent := admin
	agent.User.Role = auth.RoleOperatorL2
	s := NewTemplates(nil) // All rejected requests must stop before a transaction.
	check := func(got, want error) {
		t.Helper()
		if !errors.Is(got, want) {
			t.Fatalf("got %v, want %v", got, want)
		}
	}
	valid := Template{ID: id, Version: 1, Title: "A", Category: "B", Source: "hi"}
	_, err := s.Create(ctx, admin, uuid.Nil, valid)
	check(err, ErrSettingsValidation)
	_, err = s.Replace(ctx, agent, valid)
	check(err, auth.ErrAccessDenied)
	_, err = s.Replace(ctx, admin, Template{})
	check(err, ErrSettingsValidation)
	_, err = s.Render(ctx, agent, id, id, 0)
	check(err, ErrSettingsValidation)
	_, err = s.List(ctx, agent, "", "", true)
	check(err, auth.ErrAccessDenied)
	_, err = s.List(ctx, agent, strings.Repeat("ю", 101), "", false)
	check(err, ErrSettingsValidation)
	_, err = s.List(ctx, agent, "", strings.Repeat("я", 61), false)
	check(err, ErrSettingsValidation)
	for _, tc := range []struct{ title, category, source, problem string }{
		{" ", "B", "hi", ""}, {"A", " ", "hi", ""}, {"A", "B", "\r\n", ""},
		{strings.Repeat("😊", 101), "B", "hi", ""}, {"A", strings.Repeat("ю", 61), "hi", ""},
		{"A", "B", "{{not_supported}}", "UNKNOWN_VARIABLE"}, {"A", "B", "[a](file:///a)", "UNSAFE_LINK"},
	} {
		input := Template{ID: id, Version: 1, Title: tc.title, Category: tc.category, Source: tc.source}
		_, createErr := s.Create(ctx, admin, id, input)
		_, replaceErr := s.Replace(ctx, admin, input)
		for _, err := range []error{createErr, replaceErr} {
			if tc.problem == "" {
				check(err, ErrSettingsValidation)
			} else if err == nil || err.Error() != tc.problem {
				t.Fatal(tc, err)
			}
		}
	}
}

func TestPreviewLimitsByTarget(t *testing.T) {
	id := uuid.New()
	p := auth.Principal{User: auth.User{CompanyID: &id, Role: auth.RoleOperatorL1}}
	for target, limit := range map[string]int{"message": 4000, "welcome": 4000, "faq": 10000, "broadcast": 20000} {
		t.Run(target, func(t *testing.T) {
			src := strings.Repeat("😊", limit)
			doc, err := Preview(p, src, target)
			if err != nil || doc.Text != src {
				t.Fatal(err)
			}
			_, err = Preview(p, src+"a", target)
			var problem *richtext.Problem
			if !errors.As(err, &problem) || problem.Limit != limit || problem.Actual != limit+1 {
				t.Fatal(err)
			}
		})
	}
	if _, err := Preview(p, "text", "unknown"); !errors.Is(err, ErrSettingsValidation) {
		t.Fatal(err)
	}
	if _, err := Preview(p, "  ", "faq"); !errors.Is(err, ErrSettingsValidation) {
		t.Fatal(err)
	}
	p.User.IsBlocked = true
	if _, err := Preview(p, "text", "message"); !errors.Is(err, auth.ErrAccessDenied) {
		t.Fatal(err)
	}
}
