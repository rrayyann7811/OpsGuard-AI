"""Upgrade pre-Alembic SQLite installations without dropping history."""

import hashlib, json
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"


def upgrade():
    conn = op.get_bind()
    if conn.dialect.name != "sqlite":
        return

    def columns(table):
        return {c["name"]: c for c in sa.inspect(conn).get_columns(table)}

    for table, name, kind in [
        ("services", "depends_on", sa.JSON()),
        ("incidents", "template", sa.Text()),
        ("incidents", "recurrence_of", sa.String(36)),
        ("changes", "authored_at", sa.DateTime()),
    ]:
        if name not in columns(table):
            op.add_column(table, sa.Column(name, kind))
    if "github_identity" not in columns("changes"):
        op.add_column("changes", sa.Column("github_identity", sa.String(64)))
        seen = set()
        for row in conn.execute(
            sa.text(
                "SELECT id,service,kind,commit_sha,version FROM changes WHERE source='github' ORDER BY id"
            )
        ).all():
            identity = (
                ("commit", row.commit_sha.lower())
                if row.commit_sha
                else ("release", row.version)
            )
            key = hashlib.sha256(
                json.dumps([row.service, row.kind, *identity]).encode()
            ).hexdigest()
            if key not in seen:
                conn.execute(
                    sa.text("UPDATE changes SET github_identity=:key WHERE id=:id"),
                    dict(key=key, id=row.id),
                )
                seen.add(key)
        op.create_index(
            "ux_changes_github_identity", "changes", ["github_identity"], unique=True
        )
    for table in ("incidents", "incident_events"):
        # Supplying the reflected table preserves unnamed SQLite CHECKs.
        original = sa.Table(table, sa.MetaData(), autoload_with=conn)
        with op.batch_alter_table(table, copy_from=original) as batch:
            for name, column in columns(table).items():
                if (
                    name in ("endpoint", "http_status", "request_id", "duration_ms")
                    and not column["nullable"]
                ):
                    batch.alter_column(
                        name, existing_type=column["type"], nullable=True
                    )
    # A confirmed change ID is historical evidence after the change expires.
    for fk in sa.inspect(conn).get_foreign_keys("investigation_feedback"):
        if fk["constrained_columns"] == ["change_id"]:
            with op.batch_alter_table(
                "investigation_feedback",
                naming_convention={"fk": "fk_%(column_0_name)s"},
            ) as batch:
                batch.drop_constraint(fk["name"] or "fk_change_id", type_="foreignkey")

    # Feedback retains the ID even after the last change has expired.
    ddl = conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='changes'"
    ).scalar_one()
    if "AUTOINCREMENT" not in ddl.upper():
        with op.batch_alter_table(
            "changes", recreate="always", table_kwargs={"sqlite_autoincrement": True}
        ):
            pass
