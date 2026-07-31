from contextlib import asynccontextmanager
from fastapi import FastAPI, status
from fastapi.exceptions import RequestValidationError, HTTPException
from starlette.exceptions import HTTPException as StarletteHTTPException
from app.config import settings
from app.db.session import close_db, init_db
from app.errors import (
    AppError,
    app_error_handler,
    validation_exception_handler,
    http_exception_handler,
    unhandled_exception_handler,
)


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    await init_db()
    try:
        yield
    finally:
        await close_db()


app = FastAPI(
    title="AI Diff Review Service",
    version=settings.version,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None
)


# Register Exception Handlers
app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)


@app.get("/health", status_code=status.HTTP_200_OK)
async def get_health():
    return {
        "status": "ok",
        "version": settings.version,
        "uptimeSeconds": settings.get_uptime_seconds()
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
            "rateLimitPerMinute": settings.rate_limit_per_minute
        }
    }
