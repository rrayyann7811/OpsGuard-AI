"""Durable channel routing and delivery outcomes."""

from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"


def upgrade():
    op.add_column("notifications_outbox", sa.Column("routed_at", sa.DateTime))
    op.create_index(
        "ix_notifications_outbox_routed_at", "notifications_outbox", ["routed_at"]
    )
    op.create_table(
        "notification_channels",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("credentials", sa.Text, nullable=False),
        sa.Column("retry_at", sa.DateTime),
        sa.Column("rules", sa.JSON, nullable=False),
        sa.Column("created", sa.DateTime, nullable=False),
    )
    op.create_table(
        "notification_deliveries",
        sa.Column(
            "notification_id",
            sa.Integer,
            sa.ForeignKey("notifications_outbox.id"),
            primary_key=True,
        ),
        sa.Column(
            "channel_id",
            sa.Integer,
            sa.ForeignKey("notification_channels.id"),
            primary_key=True,
        ),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("next_at", sa.DateTime, nullable=False),
        sa.Column("sent_at", sa.DateTime),
        sa.Column("error", sa.String),
    )
    op.create_index("ix_delivery_due", "notification_deliveries", ["status", "next_at"])
    op.create_index(
        "ix_outbox_entity", "notifications_outbox", ["kind", "entity_id", "id"]
    )


def downgrade():
    op.drop_table("notification_deliveries")
    op.drop_table("notification_channels")
    op.drop_index("ix_outbox_entity", table_name="notifications_outbox")
    op.drop_index(
        "ix_notifications_outbox_routed_at", table_name="notifications_outbox"
    )
    op.drop_column("notifications_outbox", "routed_at")
