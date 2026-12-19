-- Проверка через psql после применения четырёх проектов SQL в отдельной тестовой БД.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO companies(name) VALUES ('Тест') RETURNING id AS co \gset
INSERT INTO companies(name) VALUES ('Сосед') RETURNING id AS other \gset
INSERT INTO users(company_id,full_name,role,login,password_hash) VALUES
 (:'co','Первый','operator_l1',gen_random_uuid()::text,'test') RETURNING id AS op \gset
INSERT INTO users(company_id,full_name,role,login,password_hash) VALUES
 (:'co','Второй','operator_l1',gen_random_uuid()::text,'test') RETURNING id AS op2 \gset
INSERT INTO clients(company_id,telegram_user_id,telegram_chat_id) VALUES (:'co',1,1),(:'co',2,2);
INSERT INTO company_sla_policies(company_id) VALUES (:'co') RETURNING id AS policy \gset
INSERT INTO company_schedule_versions(company_id,version,schedule) VALUES (:'co',1,'[]') RETURNING id AS schedule \gset
INSERT INTO tickets(company_id,client_id,sla_policy_id,schedule_version_id,status,escalation_level,queued_at)
 SELECT company_id,id,:'policy',:'schedule','new','l1',now() FROM clients WHERE company_id=:'co';
INSERT INTO ticket_cycles(ticket_id,cycle_number,sla_policy_id,schedule_version_id,escalation_level,started_at)
 SELECT id,1,sla_policy_id,schedule_version_id,escalation_level,now() FROM tickets WHERE company_id=:'co';
SET LOCAL ROLE support_api_svc;
SELECT set_config('app.current_company_id',:'co',true);
INSERT INTO operator_presence(company_id,operator_id) VALUES (:'co',:'op'),(:'co',:'op2');
INSERT INTO reply_templates(company_id,title,category,source,created_by,updated_by)
 VALUES (:'co','Привет','Общее','**{{greeting}}**',:'op',:'op');
INSERT INTO ticket_offers(company_id,operator_id,ticket_id,cycle_number,level,queued_at,offered_at,expires_at)
 SELECT company_id,:'op',id,1,'l1',queued_at,now(),now()+interval '45s' FROM tickets WHERE company_id=:'co' LIMIT 1;
DO $$
DECLARE r ticket_offers%ROWTYPE; idx text;
BEGIN
 SELECT * INTO STRICT r FROM ticket_offers;
 BEGIN
  INSERT INTO ticket_offers(company_id,operator_id,ticket_id,cycle_number,level,queued_at,offered_at,expires_at)
   SELECT r.company_id,operator_id,r.ticket_id,1,'l1',now(),now(),r.expires_at FROM operator_presence WHERE operator_id<>r.operator_id;
  RAISE EXCEPTION 'ticket reserved twice';
 EXCEPTION WHEN unique_violation THEN
  GET STACKED DIAGNOSTICS idx=CONSTRAINT_NAME;
  IF idx<>'uq_open_ticket_offer' THEN RAISE; END IF;
 END;
 BEGIN
  INSERT INTO ticket_offers(company_id,operator_id,ticket_id,cycle_number,level,queued_at,offered_at,expires_at)
   SELECT r.company_id,r.operator_id,id,1,'l1',now(),now(),r.expires_at FROM tickets WHERE id<>r.ticket_id;
  RAISE EXCEPTION 'operator reserved twice';
 EXCEPTION WHEN unique_violation THEN
  GET STACKED DIAGNOSTICS idx=CONSTRAINT_NAME;
  IF idx<>'uq_open_operator_offer' THEN RAISE; END IF;
 END;
END $$;
SELECT set_config('app.current_company_id',:'other',true);
DO $$ BEGIN
 IF EXISTS(SELECT FROM reply_templates) OR EXISTS(SELECT FROM ticket_offers) OR EXISTS(SELECT FROM operator_presence)
 THEN RAISE EXCEPTION 'RLS violation'; END IF;
END $$;
ROLLBACK;
