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
    pool_options = {"poolclass": StaticPool} if sqlite and url.database in (None, "", ":memory:") else {
        "pool_size": settings.pool_size, "max_overflow": settings.max_overflow,
    }
    engine = create_engine(url, connect_args={"check_same_thread": False} if sqlite else {}, **pool_options)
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
    from sqlalchemy import inspect
    Base.metadata.create_all(bind=bind)
    with bind.begin() as connection:
        migrate_services(connection)
        migrate_changes(connection)
        columns = {col["name"] for col in inspect(connection).get_columns("incidents")}
        for name, kind in (("template", "TEXT"), ("recurrence_of", "VARCHAR(36)")):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE incidents ADD COLUMN {name} {kind}")
    if bind.dialect.name == "sqlite":
        migrate_optional_fields(bind)


def migrate_optional_fields(bind):
    """SQLite requires rebuilding tables to relax NOT NULL constraints."""
    from sqlalchemy import inspect
    from app.models import Incident, IncidentEvent
    with bind.connect() as conn:
        tables = []
        for table in (Incident.__table__, IncidentEvent.__table__):
            columns = inspect(conn).get_columns(table.name)
            if any(col["name"] in {"endpoint", "http_status", "request_id", "duration_ms"}
                   and not col["nullable"] for col in columns):
                tables.append(table)
        if not tables:
            return
        conn.commit()
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            for table in tables:
                names = ", ".join(f'"{col.name}"' for col in table.columns)
                conn.exec_driver_sql(f"CREATE TEMP TABLE old_rows AS SELECT {names} FROM {table.name}")
                table.drop(conn)
                table.create(conn)
                conn.exec_driver_sql(f"INSERT INTO {table.name} ({names}) SELECT {names} FROM old_rows")
                conn.exec_driver_sql("DROP TABLE temp.old_rows")
            if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise RuntimeError("Foreign key violation during incident migration")
            conn.commit()
        finally:
            conn.rollback()
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def migrate_changes(connection):
    """Keep historical duplicates, reserving their identity on the first row."""
    from sqlalchemy import inspect, select
    from app.models import Change, github_identity
    columns = {col["name"] for col in inspect(connection).get_columns("changes")}
    if "authored_at" not in columns:
        connection.exec_driver_sql("ALTER TABLE changes ADD COLUMN authored_at TIMESTAMP")
    if "github_identity" not in columns:
        connection.exec_driver_sql("ALTER TABLE changes ADD COLUMN github_identity VARCHAR(64)")
        rows = connection.execute(select(Change.id, Change.service, Change.kind, Change.commit_sha, Change.version)
                                  .where(Change.source == "github").order_by(Change.id)).all()
        seen = set()
        for row in rows:
            key = github_identity(row.service, row.kind, row.commit_sha, row.version)
            if key not in seen:
                connection.execute(Change.__table__.update().where(Change.id == row.id).values(github_identity=key))
                seen.add(key)
        connection.exec_driver_sql("CREATE UNIQUE INDEX ux_changes_github_identity ON changes(github_identity)")


def migrate_services(connection):
    from sqlalchemy import inspect
    if "depends_on" not in {col["name"] for col in inspect(connection).get_columns("services")}:
        connection.exec_driver_sql("ALTER TABLE services ADD COLUMN depends_on JSON")


def seed_services(factory, config):
    from app.models import Service
    from app.service_catalog import demo_urls
    with factory.begin() as db:
        for name, url in demo_urls(config).items():
            if db.get(Service, name) is None:
                db.add(Service(name=name, display_name=name, base_url=url, source_root=f"services/{name}"))
