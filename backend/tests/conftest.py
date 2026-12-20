import pytest
from app.database import build_engine
from unittest.mock import patch


@pytest.fixture(autouse=True)
def isolated_database():
    engine = build_engine("sqlite:///:memory:")
    with patch("app.main.engine", engine):
        yield
    engine.dispose()
