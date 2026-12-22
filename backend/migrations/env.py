"""Online migrations for both the CLI and application startup."""

from alembic import context
from app.database import Base, engine
from app import models, investigation_models


def run(connection):
    sqlite = connection.dialect.name == "sqlite"
    try:
        if sqlite:
            # Legacy SQLite table rebuilds require disabling FK checks before BEGIN.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        context.configure(
            connection=connection, target_metadata=Base.metadata, render_as_batch=sqlite
        )
        with context.begin_transaction():
            context.run_migrations()
        if sqlite:
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise RuntimeError("Foreign key violation during upgrade")
            connection.commit()
    finally:
        if sqlite:
            connection.rollback()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")


with context.config.attributes.get("engine", engine).connect() as connection:
    run(connection)
