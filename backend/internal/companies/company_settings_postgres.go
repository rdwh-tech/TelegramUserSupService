package companies

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

func (r *PostgresRepository) LockCompany(ctx context.Context, id uuid.UUID) (Company, error) {
	var row models.Company
	err := r.db.WithContext(ctx).Clauses(clause.Locking{Strength: "UPDATE"}).Where("id = ?", id).First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return Company{}, ErrSettingsNotFound
	}
	if err != nil {
		return Company{}, r.fail(ctx, "lock company", err)
	}
	return Company{ID: row.ID, Name: row.Name, Description: row.Description, IsActive: row.IsActive, CreatedAt: row.CreatedAt, UpdatedAt: row.UpdatedAt}, nil
}

func (r *PostgresRepository) SaveCompany(ctx context.Context, value Company) error {
	res := r.db.WithContext(ctx).Model(&models.Company{}).Where("id = ?", value.ID).Updates(map[string]any{"name": value.Name, "description": value.Description, "updated_at": value.UpdatedAt})
	if res.Error != nil {
		return r.fail(ctx, "save company", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrSettingsNotFound
	}
	return nil
}

func (r *PostgresRepository) Schedule(ctx context.Context, companyID uuid.UUID) ([]Schedule, error) {
	var rows []struct {
		ID, CompanyID      uuid.UUID
		DayOfWeek          int
		IsWorkingDay       bool
		StartTime, EndTime *string
		Timezone           string
	}
	err := r.db.WithContext(ctx).Raw(`SELECT id, company_id, day_of_week, is_working_day,
		to_char(start_time, 'HH24:MI') AS start_time, to_char(end_time, 'HH24:MI') AS end_time, timezone
		FROM company_schedules WHERE company_id = ? ORDER BY day_of_week`, companyID).Scan(&rows).Error
	if err != nil {
		return nil, r.fail(ctx, "load schedule", err)
	}
	result := make([]Schedule, 0, len(rows))
	for _, row := range rows {
		result = append(result, Schedule{row.ID, row.CompanyID, row.DayOfWeek, row.IsWorkingDay, row.StartTime, row.EndTime, row.Timezone})
	}
	return result, nil
}

func (r *PostgresRepository) SaveSchedule(ctx context.Context, companyID uuid.UUID, days []Schedule) error {
	for _, day := range days {
		res := r.db.WithContext(ctx).Model(&models.CompanySchedule{}).Where("id = ? AND company_id = ?", day.ID, companyID).
			Updates(map[string]any{"is_working_day": day.IsWorkingDay, "start_time": day.StartTime, "end_time": day.EndTime})
		if res.Error != nil {
			return r.fail(ctx, "save schedule", res.Error)
		}
		if res.RowsAffected != 1 {
			return ErrSettingsNotFound
		}
	}
	return nil
}

func (r *PostgresRepository) SnapshotSchedule(ctx context.Context, companyID uuid.UUID, onlyIfMissing bool) error {
	where := ""
	if onlyIfMissing {
		where = "HAVING NOT EXISTS (SELECT 1 FROM company_schedule_versions WHERE company_id = ?)"
	}
	query := `INSERT INTO company_schedule_versions (company_id, version, schedule)
		SELECT ?, COALESCE((SELECT max(version) + 1 FROM company_schedule_versions WHERE company_id = ?), 1),
		COALESCE(jsonb_agg(jsonb_build_object('day_of_week', day_of_week, 'is_working_day', is_working_day,
		'start_time', start_time, 'end_time', end_time, 'timezone', timezone) ORDER BY day_of_week), '[]'::jsonb)
		FROM company_schedules WHERE company_id = ? ` + where
	args := []any{companyID, companyID, companyID}
	if onlyIfMissing {
		args = append(args, companyID)
	}
	if err := r.db.WithContext(ctx).Exec(query, args...).Error; err != nil {
		return r.fail(ctx, "snapshot schedule", err)
	}
	return nil
}

func (r *PostgresRepository) ActiveSLA(ctx context.Context, companyID uuid.UUID) (SLA, error) {
	var row models.CompanySLAPolicy
	err := r.db.WithContext(ctx).Where("company_id = ? AND is_active = true", companyID).Order("version DESC").First(&row).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return SLA{}, ErrSettingsNotFound
	}
	if err != nil {
		return SLA{}, r.fail(ctx, "load SLA", err)
	}
	get := func(value *int) int {
		if value == nil {
			return 0
		}
		return *value
	}
	return SLA{ID: row.ID, CompanyID: row.CompanyID, Version: row.Version, FRTL1: get(row.FRTLimitMinutesL1), TTRL1: get(row.TTRLimitMinutesL1),
		ARTL1: get(row.ARTLimitMinutesL1), FRTL2: get(row.FRTLimitMinutesL2), TTRL2: get(row.TTRLimitMinutesL2), ARTL2: get(row.ARTLimitMinutesL2), IsActive: row.IsActive, CreatedAt: row.CreatedAt}, nil
}

func (r *PostgresRepository) SaveSLA(ctx context.Context, next SLA, previousID uuid.UUID) error {
	res := r.db.WithContext(ctx).Model(&models.CompanySLAPolicy{}).Where("id = ? AND company_id = ? AND is_active = true", previousID, next.CompanyID).Update("is_active", false)
	if res.Error != nil {
		return r.fail(ctx, "deactivate SLA", res.Error)
	}
	if res.RowsAffected != 1 {
		return ErrSettingsNotFound
	}
	row := models.CompanySLAPolicy{ID: next.ID, CompanyID: next.CompanyID, Version: next.Version, FRTLimitMinutesL1: &next.FRTL1,
		TTRLimitMinutesL1: &next.TTRL1, ARTLimitMinutesL1: &next.ARTL1, FRTLimitMinutesL2: &next.FRTL2,
		TTRLimitMinutesL2: &next.TTRL2, ARTLimitMinutesL2: &next.ARTL2, IsActive: true, CreatedAt: next.CreatedAt}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.fail(ctx, "create SLA version", err)
	}
	return nil
}

func (r *PostgresRepository) AuditCompanyChange(ctx context.Context, companyID, userID uuid.UUID, action string, at time.Time) error {
	row := models.AuditLog{CompanyID: &companyID, UserID: &userID, ActionType: models.AuditActionType(action), CreatedAt: at}
	if err := r.db.WithContext(ctx).Create(&row).Error; err != nil {
		return r.fail(ctx, "audit company change", err)
	}
	return nil
}
