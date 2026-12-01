"""Request-body limit (Phase 3 review #1/#2): refused before auth or parsing."""

import asyncio
from typing import Any

from fastapi.testclient import TestClient

from api.body_limit import DEFAULT_LIMIT, BodyLimitMiddleware, mcp_body_limit
from api.main import create_app


def test_oversized_upload_request_is_refused_before_auth() -> None:
    client = TestClient(create_app())
    response = client.post(
        "/v1/uploads",
        content=b"x" * (DEFAULT_LIMIT + 1),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413


def test_small_request_still_reaches_auth() -> None:
    client = TestClient(create_app())
    response = client.post("/v1/uploads", json={"path": "/a.txt"})
    assert response.status_code != 413  # passed the limit (401, or 404 when not configured)


def test_mcp_limit_fits_a_max_base64_upload() -> None:
    ten_mb = 10 * 1024 * 1024
    assert mcp_body_limit(ten_mb) > ten_mb * 4 // 3
    middleware = BodyLimitMiddleware(app=None, limits={"/mcp": mcp_body_limit(ten_mb)})  # type: ignore[arg-type]
    assert middleware.limit_for("/mcp") == mcp_body_limit(ten_mb)
    assert middleware.limit_for("/mcp/") == mcp_body_limit(ten_mb)
    assert middleware.limit_for("/mcpx") == DEFAULT_LIMIT
    assert middleware.limit_for("/v1/uploads") == DEFAULT_LIMIT


def test_streamed_body_without_length_is_cut_off() -> None:
    """No Content-Length: bytes are counted as they arrive and reading stops at the limit."""
    read: list[int] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            read.append(len(message.get("body", b"")))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    chunks = [b"x" * 1000] * 10
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        body = chunks.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(chunks)}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    middleware = BodyLimitMiddleware(app, limits={}, default=2500)
    scope = {"type": "http", "path": "/v1/uploads", "headers": []}
    asyncio.run(middleware(scope, receive, send))
    assert sum(read) <= 3000
    assert sent[0]["status"] == 413
