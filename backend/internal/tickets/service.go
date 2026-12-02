package tickets

import (
	"context"
	"log/slog"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type Service struct {
	repo Repository
	log  *slog.Logger
}

func NewService(repo Repository, log *slog.Logger) (*Service, error) {
	if repo == nil {
		return nil, ErrValidation
	}
	if log == nil {
		log = slog.Default()
	}
	return &Service{repo: repo, log: log.With("layer", "service", "component", "tickets")}, nil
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
