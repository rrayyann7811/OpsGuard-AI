"""Index the bounded lookup of unassigned outage candidates."""

from alembic import op
from sqlalchemy import inspect

revision = "0006"
down_revision = "0005"


def has_first_seen():
    # Minimal pre-Alembic SQLite archives may have only incident IDs.
    return any(
        c["name"] == "first_seen"
        for c in inspect(op.get_bind()).get_columns("incidents")
    )


def upgrade():
    if has_first_seen():
        op.create_index(
            "ix_incident_outage_start", "incidents", ["outage_id", "first_seen"]
        )
    op.create_index("ix_alert_outage_start", "alerts", ["outage_id", "started"])


def downgrade():
    op.drop_index("ix_alert_outage_start", table_name="alerts")
    if has_first_seen():
        op.drop_index("ix_incident_outage_start", table_name="incidents")
