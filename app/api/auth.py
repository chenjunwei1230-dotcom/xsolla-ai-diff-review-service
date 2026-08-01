import json
import secrets
from starlette.types import ASGIApp, Receive, Scope, Send
from app.config import settings


class AuthenticationMiddleware:
    """
    Pure ASGI middleware enforcing Bearer token authentication on all /v1/* routes.
    Executes BEFORE FastAPI routing logic, protecting both existing and unknown routes.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/v1" or path.startswith("/v1/"):
            headers = scope.get("headers", [])
            auth_header_value: str | None = None

            for name, value in headers:
                if name.lower() == b"authorization":
                    auth_header_value = value.decode("latin1")
                    break

            if not auth_header_value:
                await self._send_unauthorized(send, "Missing or malformed Authorization header")
                return

            parts = auth_header_value.split(" ")
            if (
                len(parts) != 2
                or parts[0].lower() != "bearer"
                or not parts[1]
                or any(c.isspace() for c in parts[1])
            ):
                await self._send_unauthorized(send, "Missing or malformed Authorization header")
                return

            token = parts[1]
            expected_token = settings.api_bearer_token

            if not expected_token or not secrets.compare_digest(token, expected_token):
                await self._send_unauthorized(send, "Invalid bearer token")
                return

        await self.app(scope, receive, send)

    @staticmethod
    async def _send_unauthorized(send: Send, message: str) -> None:
        body = json.dumps({
            "error": {
                "code": "unauthorized",
                "message": message
            }
        }).encode("utf-8")

        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("utf-8")),
        ]

        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": headers,
        })
        await send({
            "type": "http.response.body",
            "body": body,
        })
