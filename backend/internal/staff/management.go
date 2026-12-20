package staff

import (
	"context"
	"encoding/json"
	"errors"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"log/slog"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

var ErrMemberNotFound = errors.New("staff member not found")

type Member struct {
	ID                 uuid.UUID
	CompanyID          uuid.UUID
	Login, FullName    string
	Role               auth.Role
	IsBlocked          bool
	ActiveTicketID     *uuid.UUID
	ActiveTicketNumber *int64
	CreatedAt          time.Time
}
type AssignedTicket struct {
	ID            uuid.UUID
	TicketNumber  int64
	ClientChatID  int64
	Status, Level string
}
type ManagementEvent struct {
	CompanyID, TicketID uuid.UUID
	Type, RoutingKey    string
	Payload             []byte
	OccurredAt          time.Time
}
type ManagementRepository interface {
	WithinCompany(context.Context, uuid.UUID, func(ManagementRepository) error) error
	ListMembers(context.Context, uuid.UUID) ([]Member, error)
	Member(context.Context, uuid.UUID, uuid.UUID, bool) (Member, error)
	SaveMember(context.Context, uuid.UUID, uuid.UUID, auth.Role, bool, bool, time.Time) error
	RevokeSessions(context.Context, uuid.UUID, time.Time) error
	AssignedTickets(context.Context, uuid.UUID, uuid.UUID) ([]AssignedTicket, error)
	ReleaseTicket(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, string, time.Time) error
	RecordReassignment(context.Context, uuid.UUID, uuid.UUID, string, string, time.Time) error
	EmitManagementEvent(context.Context, ManagementEvent) error
	AuditManagement(context.Context, uuid.UUID, uuid.UUID, uuid.UUID, string, time.Time) error
}
type ManagementService struct {
	repo   ManagementRepository
	now    func() time.Time
	logger *slog.Logger
}

func NewManagementService(repo ManagementRepository, logger *slog.Logger) (*ManagementService, error) {
	if repo == nil {
		return nil, auth.ErrValidation
	}
	if logger == nil {
		logger = slog.Default()
	}
	return &ManagementService{repo: repo, now: func() time.Time { return time.Now().UTC() }, logger: logger.With("layer", "service", "component", "staff_management")}, nil
}
func adminCompany(p auth.Principal) (uuid.UUID, error) {
	if p.User.Role != auth.RoleAdmin || p.User.IsBlocked || p.User.CompanyID == nil || *p.User.CompanyID == uuid.Nil {
		return uuid.Nil, auth.ErrAccessDenied
	}
	return *p.User.CompanyID, nil
}
func (s *ManagementService) List(ctx context.Context, p auth.Principal) ([]Member, error) {
	id, err := adminCompany(p)
	if err != nil {
		return nil, err
	}
	var result []Member
	err = s.repo.WithinCompany(ctx, id, func(repo ManagementRepository) error {
		var e error
		result, e = repo.ListMembers(ctx, id)
		return e
	})
	return result, err
}
func (s *ManagementService) Get(ctx context.Context, p auth.Principal, memberID uuid.UUID) (Member, error) {
	id, err := adminCompany(p)
	if err != nil {
		return Member{}, err
	}
	if memberID == uuid.Nil {
		return Member{}, auth.ErrValidation
	}
	var result Member
	err = s.repo.WithinCompany(ctx, id, func(repo ManagementRepository) error {
		var e error
		result, e = repo.Member(ctx, id, memberID, false)
		return e
	})
	return result, err
}
func (s *ManagementService) SetRole(ctx context.Context, p auth.Principal, memberID uuid.UUID, role auth.Role) (Member, error) {
	if role != auth.RoleOperatorL1 && role != auth.RoleOperatorL2 {
		return Member{}, auth.ErrValidation
	}
	return s.change(ctx, p, memberID, role, nil, false, "role_changed")
}
func (s *ManagementService) SetBlocked(ctx context.Context, p auth.Principal, memberID uuid.UUID, blocked bool) (Member, error) {
	return s.change(ctx, p, memberID, "", &blocked, false, map[bool]string{true: "user_blocked", false: "user_unblocked"}[blocked])
}
func (s *ManagementService) Exclude(ctx context.Context, p auth.Principal, memberID uuid.UUID) error {
	_, err := s.change(ctx, p, memberID, "", nil, true, "user_expelled")
	return err
}
func (s *ManagementService) change(ctx context.Context, p auth.Principal, memberID uuid.UUID, role auth.Role, blocked *bool, exclude bool, action string) (Member, error) {
	defer dispatch.Wake()
	companyID, err := adminCompany(p)
	if err != nil {
		return Member{}, err
	}
	if memberID == uuid.Nil || memberID == p.User.ID {
		return Member{}, auth.ErrAccessDenied
	}
	now := s.now()
	var result Member
	err = s.repo.WithinCompany(ctx, companyID, func(repo ManagementRepository) error {
		current, e := repo.Member(ctx, companyID, memberID, true)
		if e != nil {
			return e
		}
		if current.Role != auth.RoleOperatorL1 && current.Role != auth.RoleOperatorL2 {
			return auth.ErrAccessDenied
		}
		if !exclude && role != "" && current.Role == role || !exclude && blocked != nil && current.IsBlocked == *blocked {
			result = current
			return nil
		}
		release := exclude || blocked != nil && *blocked || role != "" && role != current.Role
		if release {
			assigned, e := repo.AssignedTickets(ctx, companyID, memberID)
			if e != nil {
				return e
			}
			for _, ticket := range assigned {
				if e = s.release(ctx, repo, companyID, memberID, ticket, now); e != nil {
					return e
				}
			}
		}
		if e = repo.RevokeSessions(ctx, memberID, now); e != nil {
			return e
		}
		if role != "" {
			current.Role = role
		}
		if blocked != nil {
			current.IsBlocked = *blocked
		}
		if exclude {
			current.Role = auth.RoleUnassignedOperator
			current.IsBlocked = false
		}
		if e = repo.SaveMember(ctx, companyID, memberID, current.Role, current.IsBlocked, exclude, now); e != nil {
			return e
		}
		if e = repo.AuditManagement(ctx, companyID, p.User.ID, memberID, action, now); e != nil {
			return e
		}
		current.ActiveTicketID, current.ActiveTicketNumber = nil, nil
		result = current
		return nil
	})
	if err == nil {
		s.logger.Info("staff changed", "request_id", requestctx.RequestID(ctx), "company_id", companyID, "member_id", memberID, "action", action)
	}
	return result, err
}
func (s *ManagementService) release(ctx context.Context, repo ManagementRepository, companyID, memberID uuid.UUID, ticket AssignedTicket, at time.Time) error {
	newStatus := "in_progress"
	if ticket.Level == "l1" {
		newStatus = "new"
	}
	if err := repo.ReleaseTicket(ctx, companyID, ticket.ID, memberID, newStatus, at); err != nil {
		return err
	}
	if err := repo.RecordReassignment(ctx, companyID, ticket.ID, ticket.Status, newStatus, at); err != nil {
		return err
	}
	analytics, _ := json.Marshal(map[string]any{"ticket_id": ticket.ID, "old_status": ticket.Status, "new_status": newStatus,
		"trigger_type": "system_reassign", "changed_by_user_id": nil, "escalation_level": ticket.Level, "assigned_operator_id": nil, "changed_at": at})
	if err := repo.EmitManagementEvent(ctx, ManagementEvent{CompanyID: companyID, TicketID: ticket.ID, Type: "ticket.status_changed", RoutingKey: "analytics.ticket.status_changed", Payload: analytics, OccurredAt: at}); err != nil {
		return err
	}
	bot, _ := json.Marshal(map[string]any{"ticket_id": ticket.ID, "ticket_number": ticket.TicketNumber, "telegram_chat_id": ticket.ClientChatID,
		"old_status": ticket.Status, "new_status": newStatus, "trigger_type": "system_reassign"})
	return repo.EmitManagementEvent(ctx, ManagementEvent{CompanyID: companyID, TicketID: ticket.ID, Type: "ticket.status_changed", RoutingKey: "bot." + companyID.String() + ".ticket.status_changed", Payload: bot, OccurredAt: at})
}
