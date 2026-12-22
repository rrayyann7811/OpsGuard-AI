"""Persist PagerDuty episode ownership across retries and restarts."""

from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"


def upgrade():
    op.add_column("notification_deliveries", sa.Column("page_key", sa.String(64)))
    op.create_index(
        "ix_page_order",
        "notification_deliveries",
        ["channel_id", "page_key", "notification_id"],
    )


def downgrade():
    op.drop_index("ix_page_order", table_name="notification_deliveries")
    op.drop_column("notification_deliveries", "page_key")
