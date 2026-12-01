"""Request-body size limit, enforced before any route, auth check or JSON parsing.

FastAPI reads the whole body before it runs route dependencies, so without this an anonymous
POST of any size is buffered in memory before the 401 (Phase 3 review). Requests are refused
with 413 by their `Content-Length`, and a body without one is counted while it streams.
"""

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

DEFAULT_LIMIT = 64 * 1024


class BodyTooLarge(Exception):
    pass


def mcp_body_limit(upload_max_bytes: int) -> int:
    """`upload_file` carries base64 (4/3 of the bytes) inside a JSON-RPC envelope."""
    return upload_max_bytes * 4 // 3 + 1024 * 1024


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, limits: dict[str, int], default: int = DEFAULT_LIMIT):
        self.app = app
        # Longest prefix first, so `/mcp` is not shadowed by a shorter one.
        self.limits = sorted(limits.items(), key=lambda item: -len(item[0]))
        self.default = default

    def limit_for(self, path: str) -> int:
        for prefix, limit in self.limits:
            if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                return limit
        return self.default

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("path", ""))
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    await _reject(send, 400, "invalid Content-Length")
                    return
                if declared > limit:
                    await _reject(send, 413, f"request body over {limit} bytes")
                    return

        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except BodyTooLarge:
            if not started:
                await _reject(send, 413, f"request body over {limit} bytes")


async def _reject(send: Send, status: int, error: str) -> None:
    body = json.dumps({"error": error}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
