"""Keep SLA's attribution of a rating to the operator captured by the event."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ticket_rating_facts",
        sa.Column("company_id", sa.UUID(), primary_key=True),
        sa.Column("ticket_id", sa.UUID(), primary_key=True),
        sa.Column("handled_by_operator_id", sa.UUID()),
        sa.Column("rated_at", sa.DateTime(timezone=True), nullable=False),
        schema="analytics",
    )
    op.execute("ALTER TABLE analytics.ticket_rating_facts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE analytics.ticket_rating_facts FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON analytics.ticket_rating_facts
        USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
    """)


def downgrade() -> None:
    op.drop_table("ticket_rating_facts", schema="analytics")
