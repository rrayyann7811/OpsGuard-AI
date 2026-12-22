"""Persist recovery holds and bound outstanding rate limits from older workers."""

from datetime import datetime, timedelta, timezone

from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"


def upgrade():
    op.add_column("alerts", sa.Column("recovering_since", sa.DateTime))
    limit = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=15)
    channels = sa.table("notification_channels", sa.column("retry_at", sa.DateTime))
    deliveries = sa.table(
        "notification_deliveries",
        sa.column("next_at", sa.DateTime),
        sa.column("status", sa.String),
    )
    op.execute(
        channels.update().where(channels.c.retry_at > limit).values(retry_at=limit)
    )
    op.execute(
        deliveries.update()
        .where(deliveries.c.status == "pending", deliveries.c.next_at > limit)
        .values(next_at=limit)
    )


def downgrade():
    op.drop_column("alerts", "recovering_since")
