"""Persist SLA notifications until RabbitMQ confirms publication."""

import sqlalchemy as sa
from alembic import op

revision = "sla_outbox_v1"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sla_outbox",
        sa.Column("company_id", sa.UUID(), primary_key=True),
        sa.Column("event_id", sa.UUID(), primary_key=True),
        sa.Column("correlation_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        schema="analytics",
    )
    op.create_index(
        "ix_sla_outbox_pending", "sla_outbox", ["company_id", "available_at", "event_id"],
        schema="analytics", postgresql_where=sa.text("published_at IS NULL"),
    )
    op.execute("ALTER TABLE analytics.sla_outbox ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE analytics.sla_outbox FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON analytics.sla_outbox
        USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
    """)


def downgrade() -> None:
    op.drop_table("sla_outbox", schema="analytics")
