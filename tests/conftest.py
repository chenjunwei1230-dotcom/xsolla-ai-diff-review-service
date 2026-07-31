import os
import tempfile
import pytest

# Ensure default database URL during automated test suite runs uses a temporary SQLite file
_temp_dir = tempfile.TemporaryDirectory()
_temp_db_path = os.path.join(_temp_dir.name, "test_suite_app.db")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_temp_db_path}"

from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture
def client():
    return TestClient(app)
