package tickets

import (
	"context"
	"log/slog"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

func (s *Service) Search(ctx context.Context, p auth.Principal, filter SearchFilter) ([]Ticket, error) {
	companyID, err := company(p)
	if err != nil {
		return nil, err
	}
	if p.User.Role != auth.RoleAdmin {
		return nil, ErrAccessDenied
	}
	return s.searchCompany(ctx, companyID, filter)
}

func (s *Service) searchCompany(ctx context.Context, companyID uuid.UUID, filter SearchFilter) ([]Ticket, error) {
	if filter.Limit == 0 {
		filter.Limit = 100
	}
	if filter.Limit < 1 || filter.Limit > 100 || filter.Offset < 0 || filter.Offset > 10000 ||
		filter.CreatedFrom != nil && filter.CreatedTo != nil && filter.CreatedFrom.After(*filter.CreatedTo) {
		return nil, ErrValidation
	}
	switch filter.Status {
	case "", "new", "in_progress", "waiting_client", "closed":
	default:
		return nil, ErrValidation
	}
	var result []Ticket
	err := s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		var e error
		result, e = repo.Search(ctx, companyID, filter)
		return e
	})
	if err == nil {
		s.log.Debug("tickets searched", "request_id", requestctx.RequestID(ctx), "company_id", companyID, "count", len(result))
	}
	return result, err
}

func (s *Service) Archive(ctx context.Context, p auth.Principal, filter SearchFilter) ([]Ticket, error) {
	filter.Status = "closed"
	companyID, err := company(p)
	if err != nil {
		return nil, err
	}
	switch p.User.Role {
	case auth.RoleAdmin:
	case auth.RoleOperatorL1:
		if p.User.ID == uuid.Nil {
			return nil, ErrAccessDenied
		}
		filter.archiveLine = "l1"
		filter.closedBy = &p.User.ID
	case auth.RoleOperatorL2:
		filter.archiveLine = "l2"
	default:
		return nil, ErrAccessDenied
	}
	return s.searchCompany(ctx, companyID, filter)
}

func (s *Service) History(ctx context.Context, p auth.Principal, ticketID uuid.UUID) ([]StatusChange, error) {
	companyID, err := company(p)
	if err != nil {
		return nil, err
	}
	if ticketID == uuid.Nil {
		return nil, ErrValidation
	}
	var result []StatusChange
	err = s.repo.WithinCompany(ctx, companyID, func(repo Repository) error {
		ticket, e := repo.ByID(ctx, companyID, ticketID)
		if e != nil {
			return e
		}
		if !allowedLine(p.User.Role, ticket.EscalationLevel) {
			return ErrAccessDenied
		}
		result, e = repo.StatusHistory(ctx, companyID, ticketID)
		return e
	})
	if err == nil {
		s.log.Log(ctx, slog.LevelDebug, "ticket history loaded", "request_id", requestctx.RequestID(ctx), "ticket_id", ticketID, "count", len(result))
	}
	return result, err
}
