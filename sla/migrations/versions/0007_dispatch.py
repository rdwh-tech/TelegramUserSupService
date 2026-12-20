"""Persist tenant-scoped offer outcomes independently of SLA cycles."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE analytics.dispatch_facts (
 company_id uuid NOT NULL, offer_id uuid NOT NULL, ticket_id uuid NOT NULL,
 operator_id uuid NOT NULL, cycle_number integer NOT NULL CHECK(cycle_number>0),
 level text NOT NULL CHECK(level IN ('l1','l2')),
 queued_at timestamptz NOT NULL, offered_at timestamptz NOT NULL, resolved_at timestamptz NOT NULL,
 outcome text NOT NULL CHECK(outcome IN ('accepted','skipped','expired','cancelled')),
 reason text NOT NULL, PRIMARY KEY(company_id,offer_id),
 CHECK(queued_at<=offered_at AND offered_at<=resolved_at)
)""")
    op.execute("""CREATE INDEX ix_dispatch_period ON analytics.dispatch_facts(company_id,resolved_at,level,operator_id)""")
    op.execute("""ALTER TABLE analytics.dispatch_facts ENABLE ROW LEVEL SECURITY""")
    op.execute("""ALTER TABLE analytics.dispatch_facts FORCE ROW LEVEL SECURITY""")
    op.execute("""CREATE POLICY tenant_isolation ON analytics.dispatch_facts
 USING (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid)""")
    op.execute("""GRANT SELECT,INSERT ON analytics.dispatch_facts TO analytics_svc""")


def downgrade() -> None:
    op.drop_table("dispatch_facts", schema="analytics")
