package tickets

import (
	"context"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

func (s *Service) WaitForClient(ctx context.Context, p auth.Principal, ticketID uuid.UUID) (Ticket, error) {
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
		var e error
		result, e = lockOwned(ctx, repo, companyID, ticketID, p)
		if e != nil {
			return e
		}
		if result.Status != "in_progress" {
			return ErrTransitionForbidden
		}
		if e = repo.SaveWaiting(ctx, companyID, ticketID, now); e != nil {
			return e
		}
		result.Status, result.UpdatedAt = "waiting_client", now
		if e = repo.AddStatusChange(ctx, StatusChange{TicketID: ticketID, OldStatus: "in_progress", NewStatus: "waiting_client",
			Trigger: "operator_wait_client", UserID: p.User.ID, CreatedAt: now}); e != nil {
			return e
		}
		if e = s.emit(ctx, repo, result, "ticket.status_changed", "analytics.ticket.status_changed", now, map[string]any{
			"ticket_id": ticketID, "old_status": "in_progress", "new_status": "waiting_client", "trigger_type": "operator_wait_client",
			"changed_by_user_id": p.User.ID, "escalation_level": result.EscalationLevel, "assigned_operator_id": p.User.ID, "changed_at": now,
		}); e != nil {
			return e
		}
		return s.emit(ctx, repo, result, "ticket.status_changed", "bot."+companyID.String()+".ticket.status_changed", now, map[string]any{
			"ticket_id": ticketID, "ticket_number": result.TicketNumber, "telegram_chat_id": result.Client.TelegramChatID,
			"old_status": "in_progress", "new_status": "waiting_client", "trigger_type": "operator_wait_client",
		})
	})
	if err != nil {
		return Ticket{}, err
	}
	s.log.Info("ticket waiting for client", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID)
	return result, nil
}
