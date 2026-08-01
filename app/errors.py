from fastapi import Request, status
from fastapi.exceptions import RequestValidationError, HTTPException
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


def create_error_response(status_code: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        headers=headers,
        content={
            "error": {
                "code": code,
                "message": message
            }
        }
    )


class AppError(Exception):
    def __init__(self, code: str, message: str, status_code: int = status.HTTP_400_BAD_REQUEST, headers: dict[str, str] | None = None):
        self.code = code
        self.message = message
        self.status_code = status_code
        self.headers = headers
        super().__init__(message)


class UnauthorizedError(AppError):
    def __init__(self, message: str = "Unauthorized"):
        super().__init__(code="unauthorized", message=message, status_code=status.HTTP_401_UNAUTHORIZED)


class PayloadTooLargeError(AppError):
    def __init__(self, message: str = "Payload too large"):
        super().__init__(code="payload_too_large", message=message, status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)


class InvalidJsonError(AppError):
    def __init__(self, message: str = "Invalid JSON"):
        super().__init__(code="invalid_json", message=message, status_code=status.HTTP_400_BAD_REQUEST)


class InvalidDiffError(AppError):
    def __init__(self, message: str = "Invalid diff"):
        super().__init__(code="invalid_diff", message=message, status_code=status.HTTP_422_UNPROCESSABLE_ENTITY)


class IdempotencyConflictError(AppError):
    def __init__(self, message: str = "Idempotency conflict"):
        super().__init__(code="idempotency_conflict", message=message, status_code=status.HTTP_409_CONFLICT)


class NotFoundError(AppError):
    def __init__(self, message: str = "Not found"):
        super().__init__(code="not_found", message=message, status_code=status.HTTP_404_NOT_FOUND)


class RateLimitedError(AppError):
    def __init__(self, message: str = "Rate limit exceeded. Please wait before submitting another review.", retry_after: int | None = None):
        headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
        super().__init__(code="rate_limited", message=message, status_code=status.HTTP_429_TOO_MANY_REQUESTS, headers=headers)


class InternalError(AppError):
    def __init__(self, message: str = "Internal server error"):
        super().__init__(code="internal", message=message, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


# Exception Handlers
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return create_error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        headers=exc.headers
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return create_error_response(
        status_code=status.HTTP_400_BAD_REQUEST,
        code="invalid_json",
        message="Request payload validation failed"
    )


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code == 405:
        return create_error_response(
            status_code=405,
            code="not_found",
            message="Method not allowed"
        )
    if exc.status_code == 404:
        return create_error_response(
            status_code=404,
            code="not_found",
            message="Endpoint not found"
        )


    code_mapping = {
        400: "invalid_json",
        401: "unauthorized",
        404: "not_found",
        405: "not_found",
        409: "idempotency_conflict",
        413: "payload_too_large",
        422: "invalid_diff",
        429: "rate_limited",
        500: "internal"
    }
    code = code_mapping.get(exc.status_code, "internal")
    message = str(exc.detail) if exc.detail else "An error occurred"
    return create_error_response(
        status_code=exc.status_code,
        code=code,
        message=message
    )



async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return create_error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="internal",
        message="An unexpected error occurred"
    )
