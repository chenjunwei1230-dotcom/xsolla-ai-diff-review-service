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
from app.db.session import init_db


@pytest.fixture(autouse=True)
async def setup_test_db():
    await init_db()
    from app.services.background_tasks import BackgroundTaskManager
    from app.services.cache_coordinator import CacheCoordinator
    from app.services.sse_service import SseEventCoordinator
    app.state.task_manager = BackgroundTaskManager()
    app.state.cache_coordinator = CacheCoordinator()
    app.state.sse_coordinator = SseEventCoordinator()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
