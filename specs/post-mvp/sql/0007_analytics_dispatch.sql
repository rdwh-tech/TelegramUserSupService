-- Только Alembic сервиса SLA, revision 0007, down_revision 0006.
CREATE TABLE analytics.dispatch_facts (
 company_id uuid NOT NULL, offer_id uuid NOT NULL, ticket_id uuid NOT NULL,
 operator_id uuid NOT NULL, cycle_number integer NOT NULL CHECK(cycle_number>0),
 level text NOT NULL CHECK(level IN ('l1','l2')),
 queued_at timestamptz NOT NULL, offered_at timestamptz NOT NULL, resolved_at timestamptz NOT NULL,
 outcome text NOT NULL CHECK(outcome IN ('accepted','skipped','expired','cancelled')),
 reason text NOT NULL, PRIMARY KEY(company_id,offer_id),
 CHECK(queued_at<=offered_at AND offered_at<=resolved_at)
);
CREATE INDEX ix_dispatch_period ON analytics.dispatch_facts(company_id,resolved_at,level,operator_id);
ALTER TABLE analytics.dispatch_facts ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.dispatch_facts FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON analytics.dispatch_facts
 USING (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid);
GRANT SELECT,INSERT ON analytics.dispatch_facts TO analytics_svc;
