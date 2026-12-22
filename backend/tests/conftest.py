import os
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url
from app.database import build_engine


@pytest.fixture(autouse=True)
def isolated_database(tmp_path, monkeypatch):
    """Use a fresh file or a private Postgres schema, including on reconnect."""
    postgres = os.environ.get("TEST_POSTGRES_URL")
    if postgres:
        admin = build_engine(postgres)
        schema = "test_" + uuid4().hex
        with admin.begin() as connection:
            connection.exec_driver_sql("CREATE SCHEMA " + schema)
        url = make_url(postgres).update_query_dict(
            {"options": "-csearch_path=" + schema}
        )
        engine = build_engine(url)
        monkeypatch.setenv("TEMPLATE_STATE_PATH", str(tmp_path / "templates"))
        monkeypatch.setattr(
            "app.main.settings.template_state_path", tmp_path / "templates"
        )
    else:
        engine = build_engine("sqlite:///" + str(tmp_path / "test.db"))
    try:
        with patch("app.main.engine", engine):
            yield engine
    finally:
        engine.dispose()
        if postgres:
            with admin.begin() as connection:
                connection.exec_driver_sql("DROP SCHEMA " + schema + " CASCADE")
            admin.dispose()
