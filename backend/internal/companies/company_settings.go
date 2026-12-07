package companies

import (
	"context"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type CompanyPatch struct {
	Name        *string
	Description *string
}
type Schedule struct {
	ID, CompanyID      uuid.UUID
	DayOfWeek          int
	IsWorkingDay       bool
	StartTime, EndTime *string
	Timezone           string
}
type SchedulePatch struct {
	DayOfWeek          int
	IsWorkingDay       bool
	StartTime, EndTime *string
}
type SLA struct {
	ID, CompanyID                            uuid.UUID
	Version                                  int
	FRTL1, TTRL1, ARTL1, FRTL2, TTRL2, ARTL2 int
	IsActive                                 bool
	CreatedAt                                time.Time
}
type SLAPatch struct {
	FRTL1, TTRL1 int
	FRTL2, TTRL2 *int
}

var clockTime = regexp.MustCompile(`^([01][0-9]|2[0-3]):[0-5][0-9]$`)

func (s *SettingsService) GetCompany(ctx context.Context, p auth.Principal) (Company, error) {
	id, err := companyFor(p, false)
	if err != nil {
		return Company{}, err
	}
	var result Company
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		var e error
		result, e = repo.Company(ctx, id)
		return e
	})
	return result, err
}

func (s *SettingsService) UpdateCompany(ctx context.Context, p auth.Principal, patch CompanyPatch) (Company, error) {
	id, err := companyFor(p, true)
	if err != nil {
		return Company{}, err
	}
	if patch.Name == nil && patch.Description == nil {
		return Company{}, ErrSettingsValidation
	}
	if patch.Name != nil && (strings.TrimSpace(*patch.Name) == "" || utf8.RuneCountInString(strings.TrimSpace(*patch.Name)) > 255) {
		return Company{}, ErrSettingsValidation
	}
	var result Company
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		company, e := repo.LockCompany(ctx, id)
		if e != nil {
			return e
		}
		if patch.Name != nil {
			company.Name = strings.TrimSpace(*patch.Name)
		}
		if patch.Description != nil {
			description := strings.TrimSpace(*patch.Description)
			company.Description = nil
			if description != "" { company.Description = &description }
		}
		company.UpdatedAt = s.now()
		if e = repo.SaveCompany(ctx, company); e != nil {
			return e
		}
		if e = repo.AuditCompanyChange(ctx, id, p.User.ID, "company_settings_updated", company.UpdatedAt); e != nil {
			return e
		}
		result = company
		return nil
	})
	if err == nil {
		s.logger.Info("company updated", "request_id", requestctx.RequestID(ctx), "company_id", id)
	}
	return result, err
}

func (s *SettingsService) GetSchedule(ctx context.Context, p auth.Principal) ([]Schedule, error) {
	id, err := companyFor(p, false)
	if err != nil {
		return nil, err
	}
	var result []Schedule
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		var e error
		result, e = repo.Schedule(ctx, id)
		return e
	})
	return result, err
}

func (s *SettingsService) UpdateSchedule(ctx context.Context, p auth.Principal, patches []SchedulePatch) ([]Schedule, error) {
	id, err := companyFor(p, true)
	if err != nil {
		return nil, err
	}
	if len(patches) == 0 || len(patches) > 7 {
		return nil, ErrSettingsValidation
	}
	seen := map[int]bool{}
	for _, patch := range patches {
		if patch.DayOfWeek < 1 || patch.DayOfWeek > 7 || seen[patch.DayOfWeek] {
			return nil, ErrSettingsValidation
		}
		seen[patch.DayOfWeek] = true
		if patch.IsWorkingDay {
			if patch.StartTime == nil || patch.EndTime == nil || !clockTime.MatchString(*patch.StartTime) || !clockTime.MatchString(*patch.EndTime) || *patch.StartTime >= *patch.EndTime {
				return nil, ErrSettingsValidation
			}
		} else if patch.StartTime != nil || patch.EndTime != nil {
			return nil, ErrSettingsValidation
		}
	}
	var result []Schedule
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		if _, e := repo.LockCompany(ctx, id); e != nil {
			return e
		}
		current, e := repo.Schedule(ctx, id)
		if e != nil {
			return e
		}
		if len(current) != 7 {
			return ErrSettingsValidation
		}
		if e = repo.SnapshotSchedule(ctx, id, true); e != nil {
			return e
		}
		for i := range current {
			for _, patch := range patches {
				if current[i].DayOfWeek != patch.DayOfWeek {
					continue
				}
				current[i].IsWorkingDay, current[i].StartTime, current[i].EndTime = patch.IsWorkingDay, patch.StartTime, patch.EndTime
			}
		}
		if e = repo.SaveSchedule(ctx, id, current); e != nil {
			return e
		}
		if e = repo.SnapshotSchedule(ctx, id, false); e != nil {
			return e
		}
		if e = repo.AuditCompanyChange(ctx, id, p.User.ID, "schedule_updated", s.now()); e != nil {
			return e
		}
		result = current
		return nil
	})
	if err == nil {
		s.logger.Info("schedule updated", "request_id", requestctx.RequestID(ctx), "company_id", id)
	}
	return result, err
}

func (s *SettingsService) GetSLA(ctx context.Context, p auth.Principal) (SLA, error) {
	id, err := companyFor(p, false)
	if err != nil {
		return SLA{}, err
	}
	var result SLA
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		var e error
		result, e = repo.ActiveSLA(ctx, id)
		return e
	})
	return result, err
}

func (s *SettingsService) UpdateSLA(ctx context.Context, p auth.Principal, patch SLAPatch) (SLA, error) {
	id, err := companyFor(p, true)
	if err != nil {
		return SLA{}, err
	}
	if patch.FRTL1 <= 0 || patch.TTRL1 <= 0 || patch.FRTL2 != nil && *patch.FRTL2 <= 0 || patch.TTRL2 != nil && *patch.TTRL2 <= 0 {
		return SLA{}, ErrSettingsValidation
	}
	var result SLA
	err = s.repo.WithinCompany(ctx, id, func(repo SettingsRepository) error {
		if _, e := repo.LockCompany(ctx, id); e != nil {
			return e
		}
		current, e := repo.ActiveSLA(ctx, id)
		if e != nil {
			return e
		}
		result = current
		result.ID, result.Version, result.FRTL1, result.TTRL1, result.IsActive, result.CreatedAt = uuid.New(), current.Version+1, patch.FRTL1, patch.TTRL1, true, s.now()
		if patch.FRTL2 != nil {
			result.FRTL2 = *patch.FRTL2
		}
		if patch.TTRL2 != nil {
			result.TTRL2 = *patch.TTRL2
		}
		if e = repo.SaveSLA(ctx, result, current.ID); e != nil {
			return e
		}
		return repo.AuditCompanyChange(ctx, id, p.User.ID, "sla_settings_updated", result.CreatedAt)
	})
	if err == nil {
		s.logger.Info("SLA updated", "request_id", requestctx.RequestID(ctx), "company_id", id, "version", result.Version)
	}
	return result, err
}
