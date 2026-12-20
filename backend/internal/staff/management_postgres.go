package staff

import (
	"context"
	"errors"
	"fmt"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/outbox"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

func (r *PostgresRepository) WithinCompany(ctx context.Context, id uuid.UUID, fn func(ManagementRepository) error) error {
	return database.WithinCompany(ctx, r.db, id, func(tx *gorm.DB) error {
		if err := dispatch.Lock(tx, id); err != nil {
			return err
		}
		return fn(r.withDB(tx))
	})
}
func mapMember(row models.User) Member {
	member := Member{ID: row.ID, Login: row.Login, FullName: row.FullName, Role: auth.Role(row.Role), IsBlocked: row.IsBlocked, CreatedAt: row.CreatedAt}
	if row.CompanyID != nil {
		member.CompanyID = *row.CompanyID
	}
	return member
}
func (r *PostgresRepository) ListMembers(ctx context.Context, companyID uuid.UUID) ([]Member, error) {
	var rows []models.User
	if err := r.db.WithContext(ctx).Where("company_id = ? AND role IN ?", companyID, []string{"admin", "operator_l1", "operator_l2"}).Order("created_at, id").Find(&rows).Error; err != nil {
		return nil, r.fail(ctx, "list members", err)
	}
	members := make([]Member, 0, len(rows))
	ids := make([]uuid.UUID, 0, len(rows))
	for _, row := range rows {
		members = append(members, mapMember(row))
		ids = append(ids, row.ID)
	}
	if len(ids) == 0 {
		return members, nil
	}
	var tickets []struct {
		ID                 uuid.UUID
		TicketNumber       int64
		AssignedOperatorID uuid.UUID
	}
	if err := r.db.WithContext(ctx).Raw(`SELECT id, ticket_number, assigned_operator_id FROM tickets WHERE company_id = ? AND assigned_operator_id IN ?
		AND status IN ('in_progress','waiting_client')`, companyID, ids).Scan(&tickets).Error; err != nil {
		return nil, r.fail(ctx, "list member tickets", err)
	}
	byID := make(map[uuid.UUID]struct {
		ID     uuid.UUID
		Number int64
	}, len(tickets))
	for _, ticket := range tickets {
		byID[ticket.AssignedOperatorID] = struct {
			ID     uuid.UUID
			Number int64
		}{ticket.ID, ticket.TicketNumber}
	}
	for i := range members {
		if ticket, ok := byID[members[i].ID]; ok {
			members[i].ActiveTicketID, members[i].ActiveTicketNumber = &ticket.ID, &ticket.Number
		}
	}
	return members, nil
}
func (r *PostgresRepository) Member(ctx context.Context, companyID, id uuid.UUID, lock bool) (Member, error) {
	query := r.db.WithContext(ctx).Where("company_id = ? AND id = ?", companyID, id)
	if lock {
		query = query.Clauses(clause.Locking{Strength: "UPDATE"})
	}
	var row models.User
	err := query.First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Member{}, ErrMemberNotFound
	}
	if err != nil {
		return Member{}, r.fail(ctx, "get member", err)
	}
	member := mapMember(row)
	var ticket struct {
		ID           uuid.UUID
		TicketNumber int64
	}
	res := r.db.WithContext(ctx).Raw(`SELECT id, ticket_number FROM tickets WHERE company_id = ? AND assigned_operator_id = ? AND status IN ('in_progress','waiting_client') LIMIT 1`, companyID, id).Scan(&ticket)
	if res.Error != nil {
		return Member{}, r.fail(ctx, "get member ticket", res.Error)
	}
	if res.RowsAffected > 0 {
		member.ActiveTicketID, member.ActiveTicketNumber = &ticket.ID, &ticket.TicketNumber
	}
	return member, nil
}
func (r *PostgresRepository) SaveMember(ctx context.Context, companyID, id uuid.UUID, role auth.Role, blocked, exclude bool, at time.Time) error {
	if err := dispatch.StaffChanged(r.db, companyID, id); err != nil {
		return err
	}
	if exclude {
		// The tenant policy cannot move a row out of its company. Use the narrow
		// auth role after all tenant operations, still with an explicit scope.
		if err := r.db.WithContext(ctx).Exec(`SET LOCAL ROLE auth_api_svc`).Error; err != nil {
			return r.fail(ctx, "assume auth role for exclusion", err)
		}
	}
	updates := map[string]any{"role": models.UserRole(role), "is_blocked": blocked, "updated_at": at}
	if exclude {
		updates["company_id"] = nil
	}
	res := r.db.WithContext(ctx).Model(&models.User{}).Where("company_id = ? AND id = ?", companyID, id).Updates(updates)
	if res.Error != nil {
		return r.fail(ctx, "save member", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrMemberNotFound
	}
	return nil
}
func (r *PostgresRepository) RevokeSessions(ctx context.Context, userID uuid.UUID, at time.Time) error {
	if err := r.db.WithContext(ctx).Model(&models.UserSession{}).Where("user_id = ? AND is_revoked = false", userID).
		Updates(map[string]any{"is_revoked": true, "revoked_at": at}).Error; err != nil {
		return r.fail(ctx, "revoke member sessions", err)
	}
	return nil
}
func (r *PostgresRepository) AssignedTickets(ctx context.Context, companyID, userID uuid.UUID) ([]AssignedTicket, error) {
	var rows []struct {
		ID           uuid.UUID
		TicketNumber int64
		ClientChatID int64
		Status       string
		Level        string
	}
	err := r.db.WithContext(ctx).Raw(`SELECT t.id, t.ticket_number, c.telegram_chat_id AS client_chat_id, t.status::text AS status,
		t.escalation_level::text AS level FROM tickets t JOIN clients c ON c.id = t.client_id AND c.company_id = t.company_id
		WHERE t.company_id = ? AND t.assigned_operator_id = ? AND t.status IN ('in_progress','waiting_client') FOR UPDATE OF t`, companyID, userID).Scan(&rows).Error
	if err != nil {
		return nil, r.fail(ctx, "lock assigned tickets", err)
	}
	result := make([]AssignedTicket, 0, len(rows))
	for _, row := range rows {
		result = append(result, AssignedTicket{row.ID, row.TicketNumber, row.ClientChatID, row.Status, row.Level})
	}
	return result, nil
}
func (r *PostgresRepository) ReleaseTicket(ctx context.Context, companyID, ticketID, userID uuid.UUID, status string, at time.Time) error {
	res := r.db.WithContext(ctx).Model(&models.Ticket{}).Where("company_id = ? AND id = ? AND assigned_operator_id = ?", companyID, ticketID, userID).
		Updates(map[string]any{"assigned_operator_id": nil, "status": models.TicketStatus(status), "updated_at": at})
	if res.Error != nil {
		return r.fail(ctx, "release assigned ticket", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrMemberNotFound
	}
	return nil
}
func (r *PostgresRepository) RecordReassignment(ctx context.Context, companyID, ticketID uuid.UUID, old, next string, at time.Time) error {
	res := r.db.WithContext(ctx).Exec(`INSERT INTO ticket_status_history(id, ticket_id, old_status, new_status, trigger_type, created_at)
		SELECT ?, id, ?::ticket_status, ?::ticket_status, 'system_reassign', ? FROM tickets WHERE id = ? AND company_id = ?`,
		uuid.New(), old, next, at, ticketID, companyID)
	if res.Error != nil {
		return r.fail(ctx, "record reassignment", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrMemberNotFound
	}
	return nil
}
func (r *PostgresRepository) EmitManagementEvent(ctx context.Context, event ManagementEvent) error {
	store, err := outbox.NewStore(r.db)
	if err != nil {
		return err
	}
	correlationID, _ := uuid.Parse(requestctx.RequestID(ctx))
	_, err = store.Enqueue(ctx, r.db, outbox.Event{CompanyID: event.CompanyID, AggregateType: "ticket", AggregateID: event.TicketID,
		EventType: event.Type, RoutingKey: event.RoutingKey, CorrelationID: correlationID, Payload: event.Payload, OccurredAt: event.OccurredAt})
	if err != nil {
		return fmt.Errorf("staff repository: enqueue management event: %w", err)
	}
	return nil
}
func (r *PostgresRepository) AuditManagement(ctx context.Context, companyID, adminID, memberID uuid.UUID, action string, at time.Time) error {
	targetType, target := "user", memberID.String()
	row := models.AuditLog{CompanyID: &companyID, UserID: &adminID, ActionType: models.AuditActionType(action), TargetType: &targetType, TargetID: &target, CreatedAt: at}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.fail(ctx, "audit staff change", err)
	}
	return nil
}

func (s *ManagementService) ReleaseAssigned(ctx context.Context, db *gorm.DB, a dispatch.Actor, id uuid.UUID, at time.Time) error {
	repo, err := NewPostgresRepository(db, nil)
	if err != nil {
		return err
	}
	rows, err := repo.AssignedTickets(ctx, a.Company, a.ID)
	if err != nil {
		return err
	}
	for _, ticket := range rows {
		if ticket.ID == id {
			return s.release(ctx, repo, a.Company, a.ID, ticket, at)
		}
	}
	return ErrMemberNotFound
}
