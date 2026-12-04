import logging
import re
import time
import uuid
from http import HTTPStatus

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_ctx

REQUEST_ID_HEADER = "X-Request-ID"

# Inbound IDs are echoed into headers and logs, so only accept a conservative charset/length
# to prevent header/log injection; anything else is replaced with a fresh UUID.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")

logger = logging.getLogger("app.http")


def _resolve_request_id(inbound: str | None) -> str:
    if inbound and _VALID_REQUEST_ID.fullmatch(inbound):
        return inbound
    return uuid.uuid4().hex


class RequestContextMiddleware:
    """Propagate X-Request-ID via ContextVar + request.state and emit a structured access log.

    Implemented as pure ASGI (not BaseHTTPMiddleware) so the request ID is also stored on
    `scope["state"]`, where the 500 handler can read it after this middleware has unwound.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_ctx.set(request_id)
        started_at = time.perf_counter()
        status_code = HTTPStatus.INTERNAL_SERVER_ERROR.value

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception("request.failed")
            raise
        finally:
            logger.log(
                logging.ERROR if status_code >= 500 else logging.INFO,
                "request.completed",
                extra={
                    "request_method": scope["method"],
                    "request_path": scope["path"],
                    "request_status_code": status_code,
                    "request_duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                },
            )
            request_id_ctx.reset(token)
