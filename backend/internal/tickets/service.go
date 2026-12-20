package tickets

import (
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"

	"context"
	"encoding/json"
	"log/slog"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type BotCredentials interface{ Lookup(string) uuid.UUID }

func (s *Service) SetBotCredentials(credentials BotCredentials) { s.credentials = credentials }

type Service struct {
	credentials BotCredentials
	repo        Repository
	log         *slog.Logger
	now         func() time.Time
}

func NewService(repo Repository, log *slog.Logger) (*Service, error) {
	if repo == nil {
		return nil, ErrValidation
	}
	if log == nil {
		log = slog.Default()
	}
	return &Service{repo: repo, log: log.With("layer", "service", "component", "tickets"), now: func() time.Time { return time.Now().UTC() }}, nil
}

func company(p auth.Principal) (uuid.UUID, error) {
	if p.User.CompanyID == nil || p.User.IsBlocked || p.User.Role == auth.RoleUnassignedOperator {
		return uuid.Nil, ErrAccessDenied
	}
	return *p.User.CompanyID, nil
}

func allowedLine(role auth.Role, line string) bool {
	return role == auth.RoleAdmin || (line == "l1" && role == auth.RoleOperatorL1) || (line == "l2" && role == auth.RoleOperatorL2)
}

func (s *Service) ListQueue(ctx context.Context, p auth.Principal, line string) ([]Ticket, error) {
	id, err := company(p)
	if err != nil {
		return nil, err
	}
	if line != "l1" && line != "l2" {
		return nil, ErrValidation
	}
	if !allowedLine(p.User.Role, line) {
		return nil, ErrAccessDenied
	}
	var result []Ticket
	err = s.repo.WithinCompany(ctx, id, func(repo Repository) error {
		var loadErr error
		result, loadErr = repo.ListQueue(ctx, id, line)
		return loadErr
	})
	if err == nil {
		s.log.Debug("ticket queue listed", "request_id", requestctx.RequestID(ctx), "company_id", id, "line", line, "count", len(result))
	}
	return result, err
}

func (s *Service) MyActive(ctx context.Context, p auth.Principal) (*Ticket, error) {
	id, err := company(p)
	if err != nil {
		return nil, err
	}
	if p.User.Role != auth.RoleOperatorL1 && p.User.Role != auth.RoleOperatorL2 {
		return nil, ErrAccessDenied
	}
	var result *Ticket
	err = s.repo.WithinCompany(ctx, id, func(repo Repository) error {
		var loadErr error
		result, loadErr = repo.ActiveForOperator(ctx, id, p.User.ID)
		return loadErr
	})
	return result, err
}

func (s *Service) Get(ctx context.Context, p auth.Principal, ticketID uuid.UUID) (Ticket, error) {
	id, err := company(p)
	if err != nil {
		return Ticket{}, err
	}
	if ticketID == uuid.Nil {
		return Ticket{}, ErrValidation
	}
	var result Ticket
	err = s.repo.WithinCompany(ctx, id, func(repo Repository) error {
		var loadErr error
		result, loadErr = repo.ByID(ctx, id, ticketID)
		return loadErr
	})
	if err != nil {
		return Ticket{}, err
	}
	if !allowedLine(p.User.Role, result.EscalationLevel) {
		return Ticket{}, ErrAccessDenied
	}
	return result, nil
}

func (s *Service) Assign(ctx context.Context, p auth.Principal, ticketID uuid.UUID) (Ticket, error) {
	companyID, err := company(p)
	if err != nil {
		return Ticket{}, err
	}
	if ticketID == uuid.Nil {
		return Ticket{}, ErrValidation
	}
	if p.User.Role != auth.RoleOperatorL1 && p.User.Role != auth.RoleOperatorL2 {
		return Ticket{}, ErrAccessDenied
	}
	now := s.now()
	var result Ticket
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		if guard, ok := repo.(interface{ ManualAllowed() error }); ok {
			if err := guard.ManualAllowed(); err != nil {
				return err
			}
		}
		if err := s.assignTx(ctx, repo, p, companyID, ticketID, now, &result); err != nil {
			return err
		}
		if current, ok := repo.(*PostgresRepository); ok {
			result, err = current.LockTicket(ctx, companyID, ticketID)
			return err
		}
		return nil
	})
	if err != nil {
		return Ticket{}, err
	}
	s.log.Info("ticket assigned", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID, "operator_id", p.User.ID)
	return result, nil
}

func (s *Service) emit(ctx context.Context, repo Repository, ticket Ticket, eventType, routingKey string, at time.Time, payload any) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	correlationID, err := uuid.Parse(requestctx.RequestID(ctx))
	if err != nil {
		correlationID = uuid.New()
	}
	return repo.Emit(ctx, IntegrationEvent{CompanyID: ticket.CompanyID, TicketID: ticket.ID, Type: eventType, RoutingKey: routingKey, CorrelationID: correlationID, Payload: data, OccurredAt: at})
}

func lockOwned(ctx context.Context, repo Repository, companyID, ticketID uuid.UUID, p auth.Principal) (Ticket, error) {
	operator, err := repo.LockOperator(ctx, companyID, p.User.ID)
	if err != nil {
		return Ticket{}, err
	}
	if operator.IsBlocked || operator.CompanyID == nil || *operator.CompanyID != companyID || operator.Role != string(p.User.Role) {
		return Ticket{}, ErrAccessDenied
	}
	ticket, err := repo.LockTicket(ctx, companyID, ticketID)
	if err != nil {
		return Ticket{}, err
	}
	if ticket.AssignedOperatorID == nil || *ticket.AssignedOperatorID != p.User.ID || "operator_"+ticket.EscalationLevel != string(p.User.Role) ||
		(ticket.Status != "in_progress" && ticket.Status != "waiting_client") {
		return Ticket{}, ErrAccessDenied
	}
	return ticket, nil
}

func (s *Service) Escalate(ctx context.Context, p auth.Principal, ticketID uuid.UUID, reason *string) (Ticket, error) {
	defer dispatch.Wake()
	companyID, err := company(p)
	if err != nil {
		return Ticket{}, err
	}
	if p.User.Role != auth.RoleOperatorL1 {
		return Ticket{}, ErrAccessDenied
	}
	if ticketID == uuid.Nil {
		return Ticket{}, ErrValidation
	}
	if reason != nil {
		trimmed := strings.TrimSpace(*reason)
		if utf8.RuneCountInString(trimmed) > 1000 {
			return Ticket{}, ErrValidation
		}
		reason = &trimmed
	}
	now := s.now()
	var result Ticket
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		var loadErr error
		result, loadErr = lockOwned(ctx, repo, companyID, ticketID, p)
		if loadErr != nil {
			return loadErr
		}
		if result.EscalationLevel != "l1" {
			return ErrAccessDenied
		}
		oldStatus := result.Status
		if err := repo.SaveEscalation(ctx, result, p.User.ID, reason, now); err != nil {
			return err
		}
		result.AssignmentID = nil
		result.QueuedAt = &now
		result.Status, result.EscalationLevel, result.AssignedOperatorID = "in_progress", "l2", nil
		result.EscalationReason, result.EscalatedByUserID, result.EscalatedAt, result.UpdatedAt = reason, &p.User.ID, &now, now
		if err := repo.AddStatusChange(ctx, StatusChange{TicketID: ticketID, OldStatus: oldStatus, NewStatus: result.Status, Trigger: "operator_escalate", UserID: p.User.ID, CreatedAt: now}); err != nil {
			return err
		}
		if err := s.emit(ctx, repo, result, "ticket.status_changed", "analytics.ticket.status_changed", now, map[string]any{
			"ticket_id": ticketID, "old_status": oldStatus, "new_status": result.Status, "trigger_type": "operator_escalate",
			"changed_by_user_id": p.User.ID, "escalation_level": "l2", "assigned_operator_id": nil, "changed_at": now,
		}); err != nil {
			return err
		}
		if err := s.emit(ctx, repo, result, "ticket.escalated", "analytics.ticket.escalated", now, map[string]any{
			"ticket_id": ticketID, "escalated_by_user_id": p.User.ID, "from_level": "l1", "to_level": "l2", "reason": reason, "escalated_at": now,
		}); err != nil {
			return err
		}
		return s.emit(ctx, repo, result, "ticket.escalated", "bot."+companyID.String()+".ticket.escalated", now, map[string]any{
			"ticket_id": ticketID, "ticket_number": result.TicketNumber, "telegram_chat_id": result.Client.TelegramChatID, "escalated_at": now,
		})
	})
	if err != nil {
		return Ticket{}, err
	}
	s.log.Info("ticket escalated", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID)
	return result, nil
}

func (s *Service) Close(ctx context.Context, p auth.Principal, ticketID uuid.UUID, notes *string) (Ticket, error) {
	defer dispatch.Wake()
	companyID, err := company(p)
	if err != nil {
		return Ticket{}, err
	}
	if p.User.Role != auth.RoleOperatorL1 && p.User.Role != auth.RoleOperatorL2 {
		return Ticket{}, ErrAccessDenied
	}
	if ticketID == uuid.Nil {
		return Ticket{}, ErrValidation
	}
	if notes != nil {
		trimmed := strings.TrimSpace(*notes)
		if utf8.RuneCountInString(trimmed) > 2000 {
			return Ticket{}, ErrValidation
		}
		notes = &trimmed
	}
	now := s.now()
	var result Ticket
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		var loadErr error
		result, loadErr = lockOwned(ctx, repo, companyID, ticketID, p)
		if loadErr != nil {
			return loadErr
		}
		oldStatus := result.Status
		if err := repo.SaveClosure(ctx, result, p.User.ID, now); err != nil {
			return err
		}
		hasRating, err := repo.HasRating(ctx, ticketID)
		if err != nil {
			return err
		}
		result.AssignmentID = nil
		result.Status, result.AssignedOperatorID, result.ClosedAt, result.UpdatedAt = "closed", nil, &now, now
		if err := repo.AddStatusChange(ctx, StatusChange{TicketID: ticketID, OldStatus: oldStatus, NewStatus: "closed", Trigger: "operator_close", UserID: p.User.ID, CreatedAt: now, Comment: notes}); err != nil {
			return err
		}
		if err := s.emit(ctx, repo, result, "ticket.status_changed", "analytics.ticket.status_changed", now, map[string]any{
			"ticket_id": ticketID, "old_status": oldStatus, "new_status": "closed", "trigger_type": "operator_close",
			"changed_by_user_id": p.User.ID, "escalation_level": result.EscalationLevel, "assigned_operator_id": nil, "changed_at": now,
		}); err != nil {
			return err
		}
		return s.emit(ctx, repo, result, "ticket.closed", "bot."+companyID.String()+".ticket.closed", now, map[string]any{
			"ticket_id": ticketID, "ticket_number": result.TicketNumber, "telegram_chat_id": result.Client.TelegramChatID,
			"closed_at": now, "request_rating": !hasRating,
		})
	})
	if err != nil {
		return Ticket{}, err
	}
	s.log.Info("ticket closed", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID)
	return result, nil
}

func (s *Service) assignTx(ctx context.Context, repo Repository, p auth.Principal, companyID, ticketID uuid.UUID, now time.Time, result *Ticket) error {
	operator, err := repo.LockOperator(ctx, companyID, p.User.ID)
	if err != nil {
		return err
	}
	if operator.IsBlocked || operator.CompanyID == nil || *operator.CompanyID != companyID || operator.Role != string(p.User.Role) {
		return ErrAccessDenied
	}
	active, err := repo.HasActive(ctx, companyID, p.User.ID)
	if err != nil {
		return err
	}
	if active {
		return ErrActiveExists
	}
	*result, err = repo.LockTicket(ctx, companyID, ticketID)
	if err != nil {
		return err
	}
	if result.AssignedOperatorID != nil || "operator_"+result.EscalationLevel != string(p.User.Role) ||
		(result.EscalationLevel == "l1" && result.Status != "new") ||
		(result.EscalationLevel == "l2" && result.Status != "in_progress") {
		return ErrAlreadyTaken
	}
	oldStatus := result.Status
	if err := repo.SaveAssignment(ctx, companyID, ticketID, p.User.ID, now); err != nil {
		return err
	}
	result.QueuedAt = nil
	result.Reserved = false
	result.AssignedOperatorID = &p.User.ID
	result.Status = "in_progress"
	result.UpdatedAt = now
	if oldStatus != result.Status {
		if err := repo.AddStatusChange(ctx, StatusChange{TicketID: ticketID, OldStatus: oldStatus, NewStatus: result.Status, Trigger: "operator_take", UserID: p.User.ID, CreatedAt: now}); err != nil {
			return err
		}
		if err := s.emit(ctx, repo, *result, "ticket.status_changed", "analytics.ticket.status_changed", now, map[string]any{
			"ticket_id": ticketID, "old_status": oldStatus, "new_status": result.Status, "trigger_type": "operator_take",
			"changed_by_user_id": p.User.ID, "escalation_level": result.EscalationLevel, "assigned_operator_id": p.User.ID, "changed_at": now,
		}); err != nil {
			return err
		}
	}
	if err := s.emit(ctx, repo, *result, "ticket.assigned", "analytics.ticket.assigned", now, map[string]any{
		"ticket_id": ticketID, "operator_id": p.User.ID, "escalation_level": result.EscalationLevel, "assigned_at": now,
	}); err != nil {
		return err
	}
	return s.emit(ctx, repo, *result, "ticket.taken", "bot."+companyID.String()+".ticket.taken", now, map[string]any{
		"ticket_id": ticketID, "ticket_number": result.TicketNumber, "telegram_chat_id": result.Client.TelegramChatID,
		"escalation_level": result.EscalationLevel, "taken_at": now,
	})
}
