-- Stop dispatch writers and back up offer history before manual rollback.
-- Keep the additive ticket_released enum label for existing audit rows.
BEGIN;
DROP TRIGGER dispatch_ticket ON tickets;
DROP FUNCTION dispatch_ticket_state();
DROP TABLE ticket_offers, operator_presence;
DROP INDEX uq_dispatch_ticket_company;
ALTER TABLE tickets DROP COLUMN queued_at, DROP COLUMN assignment_id;
ALTER TABLE companies DROP COLUMN dispatch_mode, DROP COLUMN dispatch_version;
DELETE FROM schema_migrations WHERE version=11;
COMMIT;
