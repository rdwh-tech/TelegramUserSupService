package staff

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type managementRepoStub struct {
	member                     Member
	tickets                    []AssignedTicket
	events                     []ManagementEvent
	revoked, released, audited int
	company                    uuid.UUID
}

func (r *managementRepoStub) WithinCompany(_ context.Context, id uuid.UUID, fn func(ManagementRepository) error) error {
	r.company = id
	return fn(r)
}
func (r *managementRepoStub) ListMembers(context.Context, uuid.UUID) ([]Member, error) {
	return []Member{r.member}, nil
}
func (r *managementRepoStub) Member(_ context.Context, companyID, id uuid.UUID, _ bool) (Member, error) {
	if r.member.CompanyID != companyID || r.member.ID != id {
		return Member{}, ErrMemberNotFound
	}
	return r.member, nil
}
func (r *managementRepoStub) SaveMember(_ context.Context, _ uuid.UUID, _ uuid.UUID, role auth.Role, blocked, exclude bool, _ time.Time) error {
	r.member.Role, r.member.IsBlocked = role, blocked
	if exclude {
		r.member.CompanyID = uuid.Nil
	}
	return nil
}
func (r *managementRepoStub) RevokeSessions(context.Context, uuid.UUID, time.Time) error {
	r.revoked++
	return nil
}
func (r *managementRepoStub) AssignedTickets(context.Context, uuid.UUID, uuid.UUID) ([]AssignedTicket, error) {
	return r.tickets, nil
}
func (r *managementRepoStub) ReleaseTicket(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, string, time.Time) error {
	r.released++
	return nil
}
func (r *managementRepoStub) RecordReassignment(context.Context, uuid.UUID, uuid.UUID, string, string, time.Time) error {
	return nil
}
func (r *managementRepoStub) EmitManagementEvent(_ context.Context, event ManagementEvent) error {
	r.events = append(r.events, event)
	return nil
}
func (r *managementRepoStub) AuditManagement(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, string, time.Time) error {
	r.audited++
	return nil
}

func TestManagementRequiresAdminAndReleasesTickets(t *testing.T) {
	companyID, adminID, operatorID := uuid.New(), uuid.New(), uuid.New()
	repo := &managementRepoStub{member: Member{ID: operatorID, CompanyID: companyID, Role: auth.RoleOperatorL1},
		tickets: []AssignedTicket{{ID: uuid.New(), Status: "waiting_client", Level: "l1", ClientChatID: 42}}}
	service, _ := NewManagementService(repo, nil)
	operator := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	if _, err := service.List(context.Background(), operator); !errors.Is(err, auth.ErrAccessDenied) {
		t.Fatalf("operator list error=%v", err)
	}
	admin := auth.Principal{User: auth.User{ID: adminID, CompanyID: &companyID, Role: auth.RoleAdmin}}
	if _, err := service.SetRole(context.Background(), admin, operatorID, auth.RoleAdmin); !errors.Is(err, auth.ErrValidation) {
		t.Fatalf("invalid role error=%v", err)
	}
	blocked, err := service.SetBlocked(context.Background(), admin, operatorID, true)
	if err != nil || !blocked.IsBlocked || repo.released != 1 || repo.revoked != 1 || repo.audited != 1 || len(repo.events) != 2 {
		t.Fatalf("blocked=%+v repo=%+v error=%v", blocked, repo, err)
	}
	if _, err := service.SetBlocked(context.Background(), admin, operatorID, true); err != nil {
		t.Fatal(err)
	}
	if repo.revoked != 1 {
		t.Fatal("idempotent block revoked twice")
	}
}
