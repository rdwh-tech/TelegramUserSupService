-- Stop all writers and invalidate client sessions before rolling back.
BEGIN;
DROP TRIGGER ticket_message_seq ON ticket_messages;
DROP FUNCTION assign_dialog_seq();
DROP INDEX ix_client_announcements;
ALTER TABLE ticket_messages DROP COLUMN dialog_seq;
DROP TABLE miniapp_sessions;
DROP INDEX uq_mini_client_company;
DELETE FROM schema_migrations WHERE version=12;
COMMIT;
