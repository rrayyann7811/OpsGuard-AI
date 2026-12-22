"""Replace global account locks with expiring login counters."""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table(
        "login_limits",
        sa.Column("key", sa.String(140), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("expires", sa.DateTime(), nullable=False),
        sa.Column("retry_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_login_limits_expires", "login_limits", ["expires"])
    with op.batch_alter_table("users") as batch:
        batch.drop_column("failures")
        batch.drop_column("locked_until")


def downgrade():
    op.drop_table("login_limits")
    op.add_column(
        "users", sa.Column("failures", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("users", sa.Column("locked_until", sa.DateTime()))
