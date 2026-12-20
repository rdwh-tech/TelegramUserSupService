-- Manual rollback only after backup and stopping all v10 writers.
BEGIN;
DROP TABLE reply_templates;
ALTER TABLE clients DROP COLUMN first_name;
ALTER TABLE ticket_messages DROP COLUMN entities;
ALTER TABLE broadcast_campaigns DROP COLUMN entities, DROP COLUMN markdown_source;
ALTER TABLE bot_configs DROP COLUMN welcome_entities, DROP COLUMN welcome_source;
ALTER TABLE company_faqs DROP COLUMN entities, DROP COLUMN answer_source;
DELETE FROM schema_migrations WHERE version=10;
COMMIT;
