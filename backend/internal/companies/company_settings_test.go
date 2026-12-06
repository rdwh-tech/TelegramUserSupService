package companies

import (
	"context"
	"errors"
	"testing"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

func TestCompanyProfileAndScheduleValidation(t *testing.T) {
	service, repo, _, admin := settingsFixture(t)
	name := "  New company  "
	company, err := service.UpdateCompany(context.Background(), admin, CompanyPatch{Name: &name})
	if err != nil || company.Name != "New company" {
		t.Fatalf("company=%+v error=%v", company, err)
	}
	operator := admin
	operator.User.Role = auth.RoleOperatorL1
	if _, err := service.UpdateCompany(context.Background(), operator, CompanyPatch{Name: &name}); !errors.Is(err, auth.ErrAccessDenied) {
		t.Fatalf("operator error=%v", err)
	}
	for i := 1; i <= 7; i++ {
		repo.days = append(repo.days, Schedule{ID: uuid.New(), CompanyID: repo.company.ID, DayOfWeek: i, IsWorkingDay: false, Timezone: "Europe/Moscow"})
	}
	start, end := "09:00", "18:00"
	days, err := service.UpdateSchedule(context.Background(), admin, []SchedulePatch{{DayOfWeek: 1, IsWorkingDay: true, StartTime: &start, EndTime: &end}})
	if err != nil || len(days) != 7 || !days[0].IsWorkingDay || repo.snapshots != 2 {
		t.Fatalf("schedule=%+v snapshots=%d error=%v", days, repo.snapshots, err)
	}
	badEnd := "08:00"
	if _, err := service.UpdateSchedule(context.Background(), admin, []SchedulePatch{{DayOfWeek: 1, IsWorkingDay: true, StartTime: &start, EndTime: &badEnd}}); !errors.Is(err, ErrSettingsValidation) {
		t.Fatalf("invalid time error=%v", err)
	}
	if _, err := service.UpdateSchedule(context.Background(), admin, []SchedulePatch{{DayOfWeek: 1}, {DayOfWeek: 1}}); !errors.Is(err, ErrSettingsValidation) {
		t.Fatalf("duplicate day error=%v", err)
	}
}

func TestSLAVersionUsesPreviousOptionalLimits(t *testing.T) {
	service, repo, _, admin := settingsFixture(t)
	repo.policy = SLA{ID: uuid.New(), CompanyID: repo.company.ID, Version: 1, FRTL1: 15, TTRL1: 120, ARTL1: 10, FRTL2: 5, TTRL2: 60, ARTL2: 5, IsActive: true}
	updated, err := service.UpdateSLA(context.Background(), admin, SLAPatch{FRTL1: 20, TTRL1: 140})
	if err != nil || updated.Version != 2 || updated.ID == repo.policy.CompanyID || updated.FRTL2 != 5 || updated.ARTL1 != 10 {
		t.Fatalf("SLA=%+v error=%v", updated, err)
	}
	if _, err := service.UpdateSLA(context.Background(), admin, SLAPatch{FRTL1: 0, TTRL1: 140}); !errors.Is(err, ErrSettingsValidation) {
		t.Fatalf("invalid SLA error=%v", err)
	}
}
