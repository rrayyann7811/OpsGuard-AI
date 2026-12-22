from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool
from app.config import get_settings

settings = get_settings()


def sqlite_options(connection, _record):
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=5000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")


def build_engine(database_url):
    url = make_url(database_url)
    sqlite = url.get_backend_name() == "sqlite"
    pool_options = (
        {"poolclass": StaticPool}
        if sqlite and url.database in (None, "", ":memory:")
        else {
            "pool_size": settings.pool_size,
            "max_overflow": settings.max_overflow,
        }
    )
    engine = create_engine(
        url, connect_args={"check_same_thread": False} if sqlite else {}, **pool_options
    )
    if sqlite:
        event.listen(engine, "connect", sqlite_options)
    return engine


engine = build_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    with SessionLocal() as session:
        yield session


def initialize_database(bind):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["engine"] = bind
    command.upgrade(config, "head")


def lock_write(db):
    """Serialize read-modify-write transactions, including absent keys."""
    if db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    else:
        db.connection().exec_driver_sql("SELECT pg_advisory_xact_lock(684211, 2)")


def seed_services(factory, config):
    from app.models import Service
    from app.service_catalog import demo_urls

    with factory.begin() as db:
        for name, url in demo_urls(config).items():
            if db.get(Service, name) is None:
                db.add(
                    Service(
                        name=name,
                        display_name=name,
                        base_url=url,
                        source_root=f"services/{name}",
                    )
                )
