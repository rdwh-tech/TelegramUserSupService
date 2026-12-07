package web_test

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/app"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/staff"
	webtransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

type managementServiceStub struct {
	member   staff.Member
	blocked  bool
	role     auth.Role
	excluded bool
}
type invitationServiceStub struct {
	code string
	role staff.InvitationRole
}

func (*invitationServiceStub) ConnectionCode(context.Context, auth.Principal) (staff.ConnectionCode, error) {
	return staff.ConnectionCode{}, nil
}
func (s *invitationServiceStub) CreateInvitation(_ context.Context, _ auth.Principal, code string, role staff.InvitationRole) (staff.Invitation, bool, error) {
	s.code, s.role = code, role
	return staff.Invitation{}, true, nil
}
func (*invitationServiceStub) Pending(context.Context, auth.Principal) ([]staff.Invitation, error) {
	return nil, nil
}
func (*invitationServiceStub) Accept(context.Context, auth.Principal, uuid.UUID) (auth.User, error) {
	return auth.User{}, nil
}
func (*invitationServiceStub) Reject(context.Context, auth.Principal, uuid.UUID) error { return nil }

func (s *managementServiceStub) List(context.Context, auth.Principal) ([]staff.Member, error) {
	return []staff.Member{s.member}, nil
}
func (s *managementServiceStub) Get(context.Context, auth.Principal, uuid.UUID) (staff.Member, error) {
	return s.member, nil
}
func (s *managementServiceStub) SetRole(_ context.Context, _ auth.Principal, _ uuid.UUID, role auth.Role) (staff.Member, error) {
	s.role = role
	s.member.Role = role
	return s.member, nil
}
func (s *managementServiceStub) SetBlocked(_ context.Context, _ auth.Principal, _ uuid.UUID, blocked bool) (staff.Member, error) {
	s.blocked = blocked
	s.member.IsBlocked = blocked
	return s.member, nil
}
func (s *managementServiceStub) Exclude(context.Context, auth.Principal, uuid.UUID) error {
	s.excluded = true
	return nil
}

func TestStaffManagementHandlers(t *testing.T) {
	companyID, adminID, operatorID := uuid.New(), uuid.New(), uuid.New()
	authn := &ticketAuthStub{principal: auth.Principal{User: auth.User{ID: adminID, CompanyID: &companyID, Role: auth.RoleAdmin}}}
	s := &managementServiceStub{member: staff.Member{ID: operatorID, CompanyID: companyID, Login: "operator", FullName: "Operator", Role: auth.RoleOperatorL1, CreatedAt: time.Now()}}
	invites := &invitationServiceStub{}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log,
		webtransport.NewHandlerWithManagement(authn, nil, invites, nil, nil, s, log))
	for _, tc := range []struct {
		method, path, body string
		status             int
	}{
		{http.MethodGet, "/api/company/staff", "", 200},
		{http.MethodPost, "/api/company/staff/invite", `{"code":"ABC123","role":"operator_l1"}`, 200},
		{http.MethodGet, "/api/company/staff/" + operatorID.String(), "", 200},
		{http.MethodPatch, "/api/company/staff/" + operatorID.String() + "/role", `{"role":"operator_l2"}`, 200},
		{http.MethodPost, "/api/company/staff/" + operatorID.String() + "/block", "", 200},
		{http.MethodDelete, "/api/company/staff/" + operatorID.String() + "/block", "", 200},
		{http.MethodDelete, "/api/company/staff/" + operatorID.String(), "", 204},
		{http.MethodDelete, "/api/company/staff/invalid", "", 422},
	} {
		request := httptest.NewRequest(tc.method, tc.path, strings.NewReader(tc.body))
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		if response.Code != tc.status {
			t.Fatalf("%s %s: %d %s", tc.method, tc.path, response.Code, response.Body.String())
		}
	}
	if s.role != auth.RoleOperatorL2 || s.blocked || !s.excluded {
		t.Fatalf("service state=%+v", s)
	}
	if invites.code != "ABC123" || invites.role != staff.InvitationRoleL1 {
		t.Fatalf("invitation input=%+v", invites)
	}
}
