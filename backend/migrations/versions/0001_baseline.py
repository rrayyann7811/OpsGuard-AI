"""Initial full schema. Adopt existing tables for the legacy upgrade."""

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None


def upgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "changes" not in existing:
        op.create_table(
            "changes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("service", sa.String(length=63), nullable=False),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("version", sa.String(length=256), nullable=False),
            sa.Column("commit_sha", sa.String(length=64), nullable=True),
            sa.Column("author", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("url", sa.String(length=2048), nullable=True),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
            sa.Column("source", sa.String(length=64), nullable=False),
            sa.Column("authored_at", sa.DateTime(), nullable=True),
            sa.Column("github_identity", sa.String(length=64), nullable=True),
            sa.Column("delivery_id", sa.String(length=128), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("delivery_id"),
            sa.UniqueConstraint("github_identity"),
            sqlite_autoincrement=True,
        )
        op.create_index(
            "ix_changes_service_time", "changes", ["service", "timestamp"], unique=False
        )
        op.create_index(
            op.f("ix_changes_timestamp"), "changes", ["timestamp"], unique=False
        )
    if "incidents" not in existing:
        op.create_table(
            "incidents",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("service_name", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=256), nullable=False),
            sa.Column("severity", sa.String(length=16), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("template", sa.Text(), nullable=True),
            sa.Column("recurrence_of", sa.String(length=36), nullable=True),
            sa.Column("error_signature", sa.String(length=64), nullable=False),
            sa.Column("error_type", sa.String(length=128), nullable=False),
            sa.Column("error_message", sa.Text(), nullable=False),
            sa.Column("stack_trace", sa.Text(), nullable=True),
            sa.Column("endpoint", sa.String(length=512), nullable=True),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("first_seen", sa.DateTime(), nullable=False),
            sa.Column("last_seen", sa.DateTime(), nullable=False),
            sa.Column("occurrence_count", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_received_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("status IN ('OPEN','INVESTIGATING','RESOLVED')"),
            sa.CheckConstraint("occurrence_count >= 1"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_incident_dedup",
            "incidents",
            ["error_signature", "status", "last_received_at"],
            unique=False,
        )
        op.create_index(
            op.f("ix_incidents_error_signature"),
            "incidents",
            ["error_signature"],
            unique=False,
        )
        op.create_index(
            op.f("ix_incidents_last_seen"), "incidents", ["last_seen"], unique=False
        )
        op.create_index(
            op.f("ix_incidents_service_name"),
            "incidents",
            ["service_name"],
            unique=False,
        )
        op.create_index(
            op.f("ix_incidents_severity"), "incidents", ["severity"], unique=False
        )
        op.create_index(
            op.f("ix_incidents_status"), "incidents", ["status"], unique=False
        )
    if "request_metrics" not in existing:
        op.create_table(
            "request_metrics",
            sa.Column("service_name", sa.String(length=63), nullable=False),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
            sa.Column("seconds", sa.Double(), nullable=False),
            sa.Column("requests", sa.Integer(), nullable=False),
            sa.Column("count_4xx", sa.Integer(), nullable=True),
            sa.Column("count_5xx", sa.Integer(), nullable=True),
            sa.Column("request_rate", sa.Double(), nullable=False),
            sa.Column("error_rate", sa.Double(), nullable=False),
            sa.Column("p50_ms", sa.Double(), nullable=True),
            sa.Column("p95_ms", sa.Double(), nullable=True),
            sa.PrimaryKeyConstraint("service_name", "timestamp"),
        )
        op.create_index(
            op.f("ix_request_metrics_timestamp"),
            "request_metrics",
            ["timestamp"],
            unique=False,
        )
    if "services" not in existing:
        op.create_table(
            "services",
            sa.Column("name", sa.String(length=63), nullable=False),
            sa.Column("display_name", sa.String(length=128), nullable=False),
            sa.Column("base_url", sa.String(length=2048), nullable=True),
            sa.Column("depends_on", sa.JSON(), nullable=True),
            sa.Column("source_root", sa.String(length=512), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("name"),
        )
    if "incident_events" not in existing:
        op.create_table(
            "incident_events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.String(length=36), nullable=False),
            sa.Column("incident_id", sa.String(length=36), nullable=False),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
            sa.Column("request_id", sa.String(length=36), nullable=True),
            sa.Column("error_type", sa.String(length=128), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("duration_ms", sa.Float(), nullable=True),
            sa.Column("metadata", sa.JSON(), nullable=False),
            sa.ForeignKeyConstraint(
                ["incident_id"],
                ["incidents.id"],
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("event_id"),
        )
        op.create_index(
            op.f("ix_incident_events_incident_id"),
            "incident_events",
            ["incident_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_incident_events_request_id"),
            "incident_events",
            ["request_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_incident_events_timestamp"),
            "incident_events",
            ["timestamp"],
            unique=False,
        )
    if "investigation_feedback" not in existing:
        op.create_table(
            "investigation_feedback",
            sa.Column("incident_id", sa.String(length=36), nullable=False),
            sa.Column("resolved_at", sa.DateTime(), nullable=False),
            sa.Column("root_cause_service", sa.String(length=63), nullable=False),
            sa.Column("category", sa.String(length=24), nullable=False),
            sa.Column("resolution", sa.Text(), nullable=False),
            sa.Column("prediction_rating", sa.String(length=12), nullable=True),
            sa.Column("change_cause", sa.String(length=4), nullable=False),
            sa.Column("change_id", sa.Integer(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=False),
            sa.Column("action_items", sa.JSON(), nullable=False),
            sa.Column("prediction", sa.JSON(), nullable=True),
            sa.Column("suspects", sa.JSON(), nullable=False),
            sa.Column("candidates", sa.JSON(), nullable=False),
            sa.Column("indexed", sa.Boolean(), nullable=False),
            sa.Column("exported", sa.Boolean(), nullable=False),
            sa.ForeignKeyConstraint(
                ["incident_id"],
                ["incidents.id"],
            ),
            sa.PrimaryKeyConstraint("incident_id"),
        )
        op.create_index(
            op.f("ix_investigation_feedback_resolved_at"),
            "investigation_feedback",
            ["resolved_at"],
            unique=False,
        )
    if "investigations" not in existing:
        op.create_table(
            "investigations",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("incident_id", sa.String(length=36), nullable=False),
            sa.Column("service_name", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("duration_ms", sa.Float(), nullable=True),
            sa.Column("error_code", sa.String(length=64), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("evidence", sa.JSON(), nullable=False),
            sa.Column("report", sa.JSON(), nullable=True),
            sa.Column("execution_metadata", sa.JSON(), nullable=False),
            sa.CheckConstraint(
                "status IN ('QUEUED','COLLECTING_EVIDENCE','RETRIEVING_CONTEXT','INSPECTING_CODE','ANALYZING_GIT','GENERATING_REPORT','COMPLETED','FAILED','CANCELLED')"
            ),
            sa.ForeignKeyConstraint(
                ["incident_id"],
                ["incidents.id"],
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            op.f("ix_investigations_incident_id"),
            "investigations",
            ["incident_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_investigations_status"), "investigations", ["status"], unique=False
        )
        op.create_index(
            "uq_active_investigation_per_incident",
            "investigations",
            ["incident_id"],
            unique=True,
            sqlite_where=sa.text(
                "status IN ('QUEUED', 'COLLECTING_EVIDENCE', 'RETRIEVING_CONTEXT', 'INSPECTING_CODE', 'ANALYZING_GIT', 'GENERATING_REPORT')"
            ),
            postgresql_where=sa.text(
                "status IN ('QUEUED', 'COLLECTING_EVIDENCE', 'RETRIEVING_CONTEXT', 'INSPECTING_CODE', 'ANALYZING_GIT', 'GENERATING_REPORT')"
            ),
        )
    if "investigation_events" not in existing:
        op.create_table(
            "investigation_events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("investigation_id", sa.String(length=36), nullable=False),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(
                ["investigation_id"],
                ["investigations.id"],
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            op.f("ix_investigation_events_investigation_id"),
            "investigation_events",
            ["investigation_id"],
            unique=False,
        )
