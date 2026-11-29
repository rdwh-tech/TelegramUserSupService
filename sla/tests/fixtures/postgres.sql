-- Apply only to a disposable PostgreSQL instance. The RLS condition matches
-- the company_schedules policy in backend/migrations/0002_schema_and_outbox.sql.
CREATE ROLE analytics_svc NOLOGIN NOBYPASSRLS;
CREATE ROLE sla_test NOINHERIT LOGIN PASSWORD 'sla-test-password';
GRANT analytics_svc TO sla_test;

CREATE SCHEMA analytics AUTHORIZATION analytics_svc;

CREATE SCHEMA sla_test;
CREATE TABLE sla_test.schedules (company_id uuid PRIMARY KEY);
INSERT INTO sla_test.schedules VALUES
    ('00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000002');
GRANT USAGE ON SCHEMA sla_test TO analytics_svc;
GRANT SELECT ON sla_test.schedules TO analytics_svc;

ALTER TABLE sla_test.schedules ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON sla_test.schedules
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
