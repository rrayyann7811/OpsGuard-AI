from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"


def upgrade():
    if "outage_id" not in {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("incidents")
    }:
        op.add_column("incidents", sa.Column("outage_id", sa.Integer))
    op.create_table(
        "slos",
        sa.Column(
            "service", sa.String(63), sa.ForeignKey("services.name"), primary_key=True
        ),
        *(
            sa.Column(k, sa.Float, nullable=False)
            for k in ("availability", "latency_ms", "latency_target")
        )
    )
    for table in ("alerts", "outages"):
        extra = (
            [
                sa.Column("outage_id", sa.Integer),
                sa.Column("service", sa.String, nullable=False),
                sa.Column("objective", sa.String, nullable=False),
                sa.Column("rates", sa.JSON, nullable=False),
            ]
            if table == "alerts"
            else [
                sa.Column("origin", sa.String, nullable=False),
                sa.Column("ranked", sa.Boolean, nullable=False),
                sa.Column("members", sa.JSON, nullable=False),
            ]
        )
        op.create_table(
            table,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("started", sa.DateTime, nullable=False),
            sa.Column("resolved", sa.DateTime),
            *extra
        )
    live = sa.text("resolved IS NULL")
    op.create_index(
        "uq_firing_alert",
        "alerts",
        ["service", "objective"],
        unique=True,
        sqlite_where=live,
        postgresql_where=live,
    )
    op.create_table(
        "notifications_outbox",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created", sa.DateTime, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("entity_id", sa.Integer, nullable=False),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("sent_at", sa.DateTime),
    )


def downgrade():
    op.drop_column("incidents", "outage_id")
    for name in ("notifications_outbox", "outages", "alerts", "slos"):
        op.drop_table(name)
