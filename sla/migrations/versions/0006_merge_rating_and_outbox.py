"""Join the rating facts and SLA outbox migration branches."""

revision = "0006"
down_revision = ("0005", "sla_outbox_v1")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
