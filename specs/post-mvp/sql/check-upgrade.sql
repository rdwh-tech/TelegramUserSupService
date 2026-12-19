-- Одноразовая БД после API 9. Команда psql -f sql/check-upgrade.sql.
-- Проверки откатывают тестовые данные и изменения схемы.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO companies(name) VALUES ('Тест переноса') RETURNING id AS co \gset
INSERT INTO clients(company_id,telegram_user_id,telegram_chat_id) VALUES (:'co',1,1) RETURNING id AS cl \gset
INSERT INTO company_sla_policies(company_id) VALUES (:'co') RETURNING id AS policy \gset
INSERT INTO company_schedule_versions(company_id,version,schedule) VALUES (:'co',1,'[]') RETURNING id AS schedule \gset
INSERT INTO tickets(company_id,client_id,sla_policy_id,schedule_version_id,status,escalation_level)
 VALUES (:'co',:'cl',:'policy',:'schedule','new','l1') RETURNING id AS tid \gset
INSERT INTO ticket_messages(ticket_id,sender_type,content,created_at)
 VALUES (:'tid','client','**старый текст**',now()-interval '1 minute'),(:'tid','client','Второй',now());
\ir 0010_rich_text.sql
\ir 0011_dispatch.sql
\ir 0007_analytics_dispatch.sql
\ir 0012_miniapp.sql
SELECT set_config('app.current_company_id',:'co',true);
SET LOCAL ROLE support_api_svc;
DO $$ BEGIN
 IF NOT EXISTS(SELECT FROM tickets WHERE status='new' AND queued_at=created_at) OR
    NOT EXISTS(SELECT FROM ticket_messages WHERE dialog_seq=1 AND content='**старый текст**' AND entities='[]'::jsonb) OR
    NOT EXISTS(SELECT FROM ticket_messages WHERE dialog_seq=2 AND content='Второй') OR
    NOT EXISTS(SELECT FROM companies WHERE dispatch_mode='manual') THEN
   RAISE EXCEPTION 'Invalid migration result';
 END IF;
END $$;
RESET ROLE;
ROLLBACK;
