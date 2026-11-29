"""Create persisted SLA timer state for each ticket."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ticket_state",
        sa.Column("ticket_id", sa.UUID(), primary_key=True),
        sa.Column("company_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("escalation_level", sa.Text(), nullable=False),
        sa.Column("assigned_operator_id", sa.UUID()),
        sa.Column("cycle_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("escalated_at", sa.DateTime(timezone=True)),
        sa.Column("first_response_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("policy", JSONB(), nullable=False),
        sa.Column("schedule", JSONB(), nullable=False),
        sa.Column("frt_deadline", sa.DateTime(timezone=True)),
        sa.Column("ttr_deadline", sa.DateTime(timezone=True)),
        sa.Column("frt_breach_notified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ttr_breach_notified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_status_event_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_check_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        schema="analytics",
    )
    op.execute("ALTER TABLE analytics.ticket_state ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE analytics.ticket_state FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON analytics.ticket_state
        USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
    """)
    op.create_index(
        "ix_ticket_state_next_check_at",
        "ticket_state",
        ["next_check_at"],
        schema="analytics",
        postgresql_where=sa.text("next_check_at IS NOT NULL"),
    )
    op.create_index(
        "ix_ticket_state_company_status",
        "ticket_state",
        ["company_id", "status"],
        schema="analytics",
    )


def downgrade() -> None:
    op.drop_table("ticket_state", schema="analytics")
