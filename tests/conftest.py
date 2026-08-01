import os
import tempfile
import pytest

# Ensure default database URL and bearer token during automated test suite runs
_temp_dir = tempfile.TemporaryDirectory()
_temp_db_path = os.path.join(_temp_dir.name, "test_suite_app.db")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_temp_db_path}"
os.environ["API_BEARER_TOKEN"] = "test-submission-token"

from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
