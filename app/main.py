from contextlib import asynccontextmanager
from fastapi import FastAPI, status
from fastapi.exceptions import HTTPException, RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.auth import AuthenticationMiddleware
from app.api.reviews import router as reviews_router
from app.api.streams import router as streams_router
from app.config import settings
from app.db.session import close_db, init_db
from app.errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from app.core.rate_limiter import SlidingWindowRateLimiter
from app.services.background_tasks import BackgroundTaskManager
from app.services.cache_coordinator import CacheCoordinator
from app.services.job_runner import JobRunner
from app.services.sse_service import SseEventCoordinator


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    # Fail fast on startup if bearer token is missing
    if not settings.api_bearer_token or not settings.api_bearer_token.strip():
        raise RuntimeError("API_BEARER_TOKEN configuration must be non-empty.")

    await init_db()
    task_manager = BackgroundTaskManager(grace_period=5.0)
    job_runner = JobRunner(task_manager, max_concurrent=settings.max_concurrent_jobs)
    cache_coordinator = CacheCoordinator()
    sse_coordinator = SseEventCoordinator()
    rate_limiter = getattr(app_instance.state, "rate_limiter", None)
    if rate_limiter is None:
        rate_limiter = SlidingWindowRateLimiter(max_requests=settings.rate_limit_per_minute, window_seconds=60.0)
        app_instance.state.rate_limiter = rate_limiter

    app_instance.state.task_manager = task_manager
    app_instance.state.job_runner = job_runner
    app_instance.state.cache_coordinator = cache_coordinator
    app_instance.state.sse_coordinator = sse_coordinator

    try:
        yield
    finally:
        # Shutdown coordinators & background task manager before disposing DB connections
        await sse_coordinator.clear()
        cache_coordinator.clear()
        await rate_limiter.reset()
        await task_manager.shutdown()
        await close_db()


def create_app() -> FastAPI:
    application = FastAPI(
        title="AI Diff Review Service",
        version=settings.version,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.rate_limiter = SlidingWindowRateLimiter(max_requests=settings.rate_limit_per_minute, window_seconds=60.0)
    # Each app instance gets its own BackgroundTaskManager + JobRunner
    _init_task_manager = BackgroundTaskManager(grace_period=5.0)
    application.state.task_manager = _init_task_manager
    application.state.job_runner = JobRunner(_init_task_manager, max_concurrent=settings.max_concurrent_jobs)
    application.add_middleware(AuthenticationMiddleware)
    application.add_exception_handler(AppError, app_error_handler)
    application.add_exception_handler(RequestValidationError, validation_exception_handler)
    application.add_exception_handler(StarletteHTTPException, http_exception_handler)
    application.add_exception_handler(HTTPException, http_exception_handler)
    application.add_exception_handler(Exception, unhandled_exception_handler)
    application.include_router(reviews_router)
    application.include_router(streams_router)
    return application


app = create_app()


@app.get("/health", status_code=status.HTTP_200_OK)
async def get_health():
    return {
        "status": "ok",
        "version": settings.version,
        "uptimeSeconds": settings.get_uptime_seconds(),
    }


@app.get("/spec", status_code=status.HTTP_200_OK)
async def get_spec():
    return {
        "specVersion": settings.spec_version,
        "providers": settings.providers,
        "limits": {
            "maxPayloadBytes": settings.max_payload_bytes,
            "chunkBytes": settings.chunk_bytes,
            "maxConcurrentJobs": settings.max_concurrent_jobs,
            "rateLimitPerMinute": settings.rate_limit_per_minute,
        },
    }
