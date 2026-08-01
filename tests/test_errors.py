import pytest
from fastapi import FastAPI, status
from fastapi.exceptions import HTTPException, RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.errors import (
    AppError,
    InvalidJsonError,
    app_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)


def test_unknown_route_returns_error_envelope(client: TestClient):
    """
    Test 1: Requesting an unknown route from the real application returns a non-2xx
    response using the exact error envelope format (not FastAPI's default {"detail": ...}).
    """
    response = client.get("/nonexistent-route-for-testing")
    assert response.status_code == status.HTTP_404_NOT_FOUND
    data = response.json()
    assert "detail" not in data
    assert data == {
        "error": {
            "code": "not_found",
            "message": "Endpoint not found"
        }
    }


def test_request_validation_error_returns_error_envelope():
    """
    Test 2: RequestValidationError is handled using the exact error envelope.
    Registers actual production exception handlers on a test FastAPI application.
    """
    test_app = FastAPI()
    test_app.add_exception_handler(AppError, app_error_handler)
    test_app.add_exception_handler(RequestValidationError, validation_exception_handler)
    test_app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    test_app.add_exception_handler(HTTPException, http_exception_handler)
    test_app.add_exception_handler(Exception, unhandled_exception_handler)

    class DummyPayload(BaseModel):
        name: str
        count: int

    @test_app.post("/test-validation")
    async def dummy_endpoint(payload: DummyPayload):
        return {"status": "ok"}

    client = TestClient(test_app)
    response = client.post("/test-validation", json={"invalid": "payload"})

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    data = response.json()
    assert "detail" not in data
    assert data == {
        "error": {
            "code": "invalid_json",
            "message": "Request payload validation failed"
        }
    }


def test_unexpected_exception_returns_error_envelope_without_traceback():
    """
    Test 3: An unexpected exception is handled using the exact error envelope
    and does not expose a traceback or internal exception details.
    Uses TestClient(..., raise_server_exceptions=False).
    """
    test_app = FastAPI()
    test_app.add_exception_handler(AppError, app_error_handler)
    test_app.add_exception_handler(RequestValidationError, validation_exception_handler)
    test_app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    test_app.add_exception_handler(HTTPException, http_exception_handler)
    test_app.add_exception_handler(Exception, unhandled_exception_handler)

    @test_app.get("/test-unexpected-error")
    async def dummy_error_endpoint():
        raise RuntimeError("Secret internal database crash details at secret_module.py:42")

    client = TestClient(test_app, raise_server_exceptions=False)
    response = client.get("/test-unexpected-error")

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    data = response.json()
    assert "detail" not in data
    assert data == {
        "error": {
            "code": "internal",
            "message": "An unexpected error occurred"
        }
    }
    assert "Secret internal database crash details" not in response.text
    assert "traceback" not in response.text.lower()


def test_app_error_handled_via_testclient():
    """
    Test custom AppError handled through FastAPI exception handler via TestClient.
    """
    test_app = FastAPI()
    test_app.add_exception_handler(AppError, app_error_handler)
    test_app.add_exception_handler(RequestValidationError, validation_exception_handler)
    test_app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    test_app.add_exception_handler(HTTPException, http_exception_handler)
    test_app.add_exception_handler(Exception, unhandled_exception_handler)

    @test_app.get("/test-app-error")
    async def dummy_app_error_endpoint():
        raise InvalidJsonError("Custom invalid json message")

    client = TestClient(test_app)
    response = client.get("/test-app-error")

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    data = response.json()
    assert "detail" not in data
    assert data == {
        "error": {
            "code": "invalid_json",
            "message": "Custom invalid json message"
        }
    }
