package tickets

import (
	"context"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
)

func (r *PostgresRepository) SaveWaiting(ctx context.Context, companyID, ticketID uuid.UUID, at time.Time) error {
	res := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND id = ? AND status = 'in_progress'", companyID, ticketID).
		Updates(map[string]any{"status": models.TicketStatusWaitingClient, "updated_at": at})
	if res.Error != nil {
		return r.failure(ctx, "wait for client", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrTransitionForbidden
	}
	return nil
}
