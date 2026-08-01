from contextlib import asynccontextmanager
from fastapi import FastAPI, status
from fastapi.exceptions import HTTPException, RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.auth import AuthenticationMiddleware
from app.api.reviews import router as reviews_router
from app.config import settings
from app.db.session import close_db, init_db
from app.errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from app.services.background_tasks import BackgroundTaskManager
from app.services.cache_coordinator import CacheCoordinator


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    # Fail fast on startup if bearer token is missing
    if not settings.api_bearer_token or not settings.api_bearer_token.strip():
        raise RuntimeError("API_BEARER_TOKEN configuration must be non-empty.")

    await init_db()
    task_manager = BackgroundTaskManager(grace_period=5.0)
    cache_coordinator = CacheCoordinator()
    app_instance.state.task_manager = task_manager
    app_instance.state.cache_coordinator = cache_coordinator

    try:
        yield
    finally:
        # Shutdown background task manager first before disposing DB connections
        cache_coordinator.clear()
        await task_manager.shutdown()
        await close_db()


app = FastAPI(
    title="AI Diff Review Service",
    version=settings.version,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# Register Pure ASGI Authentication Middleware for /v1/* routes
app.add_middleware(AuthenticationMiddleware)

# Register Exception Handlers
app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

# Register Routers
app.include_router(reviews_router)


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
