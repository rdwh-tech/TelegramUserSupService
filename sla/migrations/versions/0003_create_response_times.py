"""Store individual customer waits used to calculate ART."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "response_times",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("ticket_id", sa.UUID(), nullable=False),
        sa.Column("company_id", sa.UUID(), nullable=False),
        sa.Column("client_message_id", sa.UUID(), nullable=False),
        sa.Column("client_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True)),
        sa.Column("wait_minutes", sa.Numeric(10, 2)),
        schema="analytics",
    )
    op.execute("ALTER TABLE analytics.response_times ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE analytics.response_times FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON analytics.response_times
        USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
    """)


def downgrade() -> None:
    op.drop_table("response_times", schema="analytics")
