package tickets

import (
	"context"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
)

func (r *PostgresRepository) Search(ctx context.Context, companyID uuid.UUID, filter SearchFilter) ([]Ticket, error) {
	query := r.db.WithContext(ctx).Where("company_id = ?", companyID)
	if filter.archiveLine != "" {
		query = query.Where("escalation_level = ?", filter.archiveLine)
	}
	if filter.closedBy != nil {
		query = query.Where("closed_by_user_id = ?", *filter.closedBy)
	}
	if filter.TicketID != nil {
		query = query.Where("id = ?", *filter.TicketID)
	}
	if filter.ClientID != nil {
		query = query.Where("client_id = ?", *filter.ClientID)
	}
	if filter.OperatorID != nil {
		query = query.Where("(assigned_operator_id = ? OR last_operator_id = ?)", *filter.OperatorID, *filter.OperatorID)
	}
	if filter.Status != "" {
		query = query.Where("status = ?", filter.Status)
	}
	if filter.CreatedFrom != nil {
		query = query.Where("created_at >= ?", *filter.CreatedFrom)
	}
	if filter.CreatedTo != nil {
		query = query.Where("created_at <= ?", *filter.CreatedTo)
	}
	var rows []models.Ticket
	if err := query.Order("created_at DESC, id DESC").Limit(filter.Limit).Offset(filter.Offset).Find(&rows).Error; err != nil {
		return nil, r.failure(ctx, "search tickets", err)
	}
	return r.withClients(ctx, rows)
}

func (r *PostgresRepository) StatusHistory(ctx context.Context, companyID, ticketID uuid.UUID) ([]StatusChange, error) {
	var rows []models.TicketStatusHistory
	err := r.db.WithContext(ctx).Model(&models.TicketStatusHistory{}).
		Joins("JOIN tickets ON tickets.id = ticket_status_history.ticket_id").
		Where("tickets.company_id = ? AND ticket_status_history.ticket_id = ?", companyID, ticketID).
		Order("ticket_status_history.created_at ASC, ticket_status_history.id ASC").Find(&rows).Error
	if err != nil {
		return nil, r.failure(ctx, "load ticket status history", err)
	}
	result := make([]StatusChange, 0, len(rows))
	for _, row := range rows {
		change := StatusChange{ID: row.ID, TicketID: row.TicketID, NewStatus: string(row.NewStatus), Trigger: string(row.TriggerType), Comment: row.Comment, CreatedAt: row.CreatedAt}
		if row.OldStatus != nil {
			change.OldStatus = string(*row.OldStatus)
		}
		if row.ChangedByUserID != nil {
			change.UserID = *row.ChangedByUserID
		}
		result = append(result, change)
	}
	return result, nil
}
