// Package migrations applies versioned PostgreSQL migrations after the API-01
// baseline has been created or adopted.
package migrations

import (
	_ "embed"
	"errors"
	"fmt"

	"gorm.io/gorm"
)

//go:embed 0002_schema_and_outbox.sql
var schemaAndOutboxSQL string

//go:embed 0003_auth.sql
var authSQL string

//go:embed 0004_client_created_at.sql
var clientCreatedAtSQL string

//go:embed 0005_bot_service_tokens.sql
var botServiceTokensSQL string

//go:embed 0006_bot_config_faq.sql
var botConfigFAQSQL string

//go:embed 0007_company_settings.sql
var companySettingsSQL string

//go:embed 0008_realtime_invitations.sql
var realtimeInvitationsSQL string

//go:embed 0009_broadcast_recipients.sql
var broadcastRecipientsSQL string

//go:embed 0010_rich_text.sql
var richTextSQL string

//go:embed 0011_dispatch.sql
var dispatchSQL string

//go:embed 0012_miniapp.sql
var miniSQL string

const (
	baselineVersion = 1
)

// Apply records the adopted API-01 baseline and applies every later migration
// once. Each version is atomic and migration runners are serialized per schema.
func Apply(db *gorm.DB) error {
	if db == nil {
		return errors.New("migrations: db is nil")
	}
	if err := db.Exec(`CREATE TABLE IF NOT EXISTS schema_migrations (
		version integer PRIMARY KEY,
		name varchar(255) NOT NULL,
		applied_at timestamptz NOT NULL DEFAULT now()
	)`).Error; err != nil {
		return fmt.Errorf("migrations: create version table: %w", err)
	}

	return db.Transaction(func(tx *gorm.DB) error {
		// Roles are database-wide while tables are schema-local, so migrations
		// across test/tenant schemas must share one database-wide lock.
		if err := tx.Exec(`SELECT pg_advisory_xact_lock(hashtextextended(current_database() || ':support-global-migrations', 0))`).Error; err != nil {
			return fmt.Errorf("migrations: acquire lock: %w", err)
		}
		if err := tx.Exec(`INSERT INTO schema_migrations (version, name)
			VALUES (?, 'api01_baseline') ON CONFLICT (version) DO NOTHING`, baselineVersion).Error; err != nil {
			return fmt.Errorf("migrations: record baseline: %w", err)
		}

		steps := []struct {
			version   int
			name, sql string
		}{
			{2, "api02_schema_and_outbox", schemaAndOutboxSQL},
			{3, "api03_auth", authSQL},
			{4, "tickets_client_created_at", clientCreatedAtSQL},
			{5, "tickets_bot_service_tokens", botServiceTokensSQL},
			{6, "bot_config_faq", botConfigFAQSQL},
			{7, "company_settings", companySettingsSQL},
			{8, "realtime_invitations", realtimeInvitationsSQL},
			{9, "broadcast_recipients", broadcastRecipientsSQL},
			{10, "rich_text", richTextSQL},
			{11, "dispatch", dispatchSQL},
			{12, "miniapp", miniSQL},
		}
		for _, step := range steps {
			var applied bool
			if err := tx.Raw(`SELECT EXISTS (SELECT 1 FROM schema_migrations WHERE version = ?)`, step.version).Scan(&applied).Error; err != nil {
				return fmt.Errorf("migrations: inspect version: %w", err)
			}
			if applied {
				continue
			}
			if err := tx.Exec(step.sql).Error; err != nil {
				return fmt.Errorf("migrations: apply version %d: %w", step.version, err)
			}
			if err := tx.Exec(`INSERT INTO schema_migrations (version, name) VALUES (?, ?)`, step.version, step.name).Error; err != nil {
				return fmt.Errorf("migrations: record version %d: %w", step.version, err)
			}
		}
		return nil
	})
}
