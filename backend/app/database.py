from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.config import get_settings

settings = get_settings()
engine = create_engine(settings.database_url, connect_args={"check_same_thread": False} if settings.database_url.startswith("sqlite") else {})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    with SessionLocal() as session:
        yield session


if settings.database_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def sqlite_options(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")


def initialize_database(bind):
    from sqlalchemy import inspect
    Base.metadata.create_all(bind=bind)
    with bind.begin() as connection:
        columns = {col["name"] for col in inspect(connection).get_columns("incidents")}
        for name, kind in (("template", "TEXT"), ("recurrence_of", "VARCHAR(36)")):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE incidents ADD COLUMN {name} {kind}")
