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
    from app.db import session as db_sess_mod
    orig_engine = db_sess_mod.engine
    orig_session_factory = db_sess_mod.AsyncSessionLocal

    await init_db()
    from app.services.background_tasks import BackgroundTaskManager
    from app.services.cache_coordinator import CacheCoordinator
    from app.services.job_runner import JobRunner
    from app.services.sse_service import SseEventCoordinator
    from app.config import settings

    fresh_task_manager = BackgroundTaskManager(grace_period=0.5)
    app.state.task_manager = fresh_task_manager
    app.state.job_runner = JobRunner(fresh_task_manager, max_concurrent=settings.max_concurrent_jobs)
    app.state.cache_coordinator = CacheCoordinator()
    app.state.sse_coordinator = SseEventCoordinator()

    try:
        yield
    finally:
        if hasattr(app.state, "task_manager") and app.state.task_manager:
            await app.state.task_manager.shutdown()
        if hasattr(app.state, "sse_coordinator") and app.state.sse_coordinator:
            await app.state.sse_coordinator.clear()

        if db_sess_mod.engine is not orig_engine:
            try:
                await db_sess_mod.engine.dispose()
            except Exception:
                pass
            db_sess_mod.engine = orig_engine
            db_sess_mod.AsyncSessionLocal = orig_session_factory


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
