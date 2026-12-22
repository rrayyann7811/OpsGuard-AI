"""Optional per-service burn-rate sampling floor."""

from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"


def upgrade():
    op.add_column("slos", sa.Column("min_requests", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("slos", "min_requests")
