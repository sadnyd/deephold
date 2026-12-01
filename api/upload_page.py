"""Browser upload page (Phase 3, D-026) at `/upload`.

Sign-in is AuthKit's OAuth authorization-code flow with PKCE. The page is a public client
identified by a Client ID Metadata Document (CIMD) that we serve at
`/upload/client-metadata.json`; AuthKit fetches it to learn the redirect URI. The resulting access
token has our `/mcp` URL as audience (resource indicator), so the upload API accepts it exactly
like an MCP token: same allowlist (D-021), `write` scope needed.

The code → token exchange goes through `POST /upload/oauth/token`, a narrow pass-through to
AuthKit's token endpoint with our fixed client id and redirect URI, so the page does not depend
on AuthKit allowing cross-origin token requests. It holds no secret: the PKCE verifier proves the
caller started the sign-in.

The page keeps the token in `sessionStorage` (gone when the tab closes) and renders server data
with `textContent` only. A strict Content-Security-Policy allows scripts from this origin only and
connections to this origin and B2.

The page is the same source as the hosted web app (`web/src/`): this router fills its
placeholders for this origin, so `/upload` and the Vercel site show the same UI (upload and the
stored-files list from `GET /v1/files`).

Hosted web app (D-035): the same page, hosted on Vercel at `WEB_APP_URL`, is a second public
client with its own CIMD at `{WEB_APP_URL}/client-metadata.json` and redirect `{WEB_APP_URL}/`.
It sends that `redirect_uri` with the code; the pass-through accepts exactly these two clients.
"""

import html
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from api.mcp_server import McpConfig

log = logging.getLogger("api.upload_page")

STATIC = Path(__file__).resolve().parent.parent / "web" / "src"
TOKEN_TIMEOUT_S = 15.0

_CSP_BODY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self' https://*.backblazeb2.com; form-action 'self'; base-uri 'none'"
)
CSP = _CSP_BODY + "; frame-ancestors 'none'"  # header; a <meta> CSP cannot set frame-ancestors
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

# RFC 7636: verifier is 43-128 chars of [A-Za-z0-9-._~]. Codes are opaque; bound them anyway.
_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_CODE = re.compile(r"^[A-Za-z0-9\-._~]{1,512}$")


class TokenRequest(BaseModel):
    code: str = Field(max_length=512)
    code_verifier: str = Field(max_length=128)
    # Omitted by the `/upload` page; the hosted web app sends its own (must be allowed).
    redirect_uri: str | None = Field(default=None, max_length=300)


class WebClient(NamedTuple):
    origin: str
    client_id: str
    redirect_uri: str


def web_client(web_app_url: str | None) -> WebClient | None:
    """The hosted web app's OAuth client, from `WEB_APP_URL` (an https origin, nothing else)."""
    if not web_app_url:
        return None
    parts = urlsplit(web_app_url.strip())
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.port is not None
        or not parts.hostname.isascii()
    ):
        raise ValueError(
            "WEB_APP_URL must be an https origin with no port, e.g. https://deephold.vercel.app"
        )
    origin = f"https://{parts.netloc.lower()}"
    return WebClient(origin, f"{origin}/client-metadata.json", f"{origin}/")


def page_urls(config: McpConfig) -> dict[str, str]:
    base = config.resource_url.removesuffix("/mcp")
    return {
        "base": base,
        "client_id": f"{base}/upload/client-metadata.json",
        "redirect_uri": f"{base}/upload",
        "resource": config.resource_url,
    }


def client_metadata(config: McpConfig) -> dict[str, Any]:
    urls = page_urls(config)
    return {
        "client_id": urls["client_id"],
        "client_name": "Deephold upload page",
        "client_uri": urls["redirect_uri"],
        "redirect_uris": [urls["redirect_uri"]],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def render_page(config: McpConfig) -> str:
    """`web/src/index.html` with its placeholders filled for this origin (see web/build.mjs)."""
    urls = page_urls(config)
    fill = {
        "__CSP__": _CSP_BODY,
        "__API_URL__": "",  # same origin
        "__CLIENT_ID__": urls["client_id"],
        "__REDIRECT_URI__": urls["redirect_uri"],
        "__BASE__": "/upload",
    }
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    for key, value in fill.items():
        page = page.replace(key, html.escape(value, quote=True))
    if "__" in page:
        raise RuntimeError("web/src/index.html has an unfilled placeholder")
    return page


def upload_page_router(
    config: McpConfig,
    auth_metadata: Callable[[], dict[str, Any]],
    post: Callable[..., httpx.Response] = httpx.post,
    web: WebClient | None = None,
) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    urls = page_urls(config)
    page_html = render_page(config)
    # redirect_uri -> client_id for every client allowed to exchange a code here.
    clients = {urls["redirect_uri"]: urls["client_id"]}
    if web is not None:
        clients[web.redirect_uri] = web.client_id

    def static(name: str, media_type: str) -> FileResponse:
        return FileResponse(STATIC / name, media_type=media_type, headers=SECURITY_HEADERS)

    @router.get("/upload")
    def page() -> HTMLResponse:
        return HTMLResponse(page_html, headers=SECURITY_HEADERS)

    @router.get("/upload/app.js")
    def script() -> FileResponse:
        return static("app.js", "text/javascript; charset=utf-8")

    @router.get("/upload/app.css")
    def stylesheet() -> FileResponse:
        return static("app.css", "text/css; charset=utf-8")

    @router.get("/upload/client-metadata.json")
    def metadata() -> JSONResponse:
        return JSONResponse(client_metadata(config), headers={"Cache-Control": "max-age=300"})

    @router.get("/upload/config.json")
    def page_config() -> JSONResponse:
        """What the page needs to start sign-in. Nothing secret."""
        try:
            authorize = str(auth_metadata()["authorization_endpoint"])
        except (httpx.HTTPError, ValueError, KeyError):
            return JSONResponse({"error": "sign-in is unavailable"}, status_code=502)
        return JSONResponse(
            {
                "authorization_endpoint": authorize,
                "client_id": urls["client_id"],
                "redirect_uri": urls["redirect_uri"],
                "resource": urls["resource"],
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/upload/oauth/token")
    def exchange(body: TokenRequest) -> JSONResponse:
        if not _CODE.match(body.code) or not _VERIFIER.match(body.code_verifier):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        redirect_uri = body.redirect_uri or urls["redirect_uri"]
        client_id = clients.get(redirect_uri)
        if client_id is None:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        try:
            token_endpoint = str(auth_metadata()["token_endpoint"])
            response = post(
                token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": body.code,
                    "code_verifier": body.code_verifier,
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "resource": urls["resource"],
                },
                headers={"Accept": "application/json"},
                timeout=TOKEN_TIMEOUT_S,
            )
            payload = response.json()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("token exchange failed", extra={"fields": {"error": type(exc).__name__}})
            return JSONResponse({"error": "sign-in is unavailable"}, status_code=502)
        if response.status_code != 200 or not isinstance(payload.get("access_token"), str):
            error = payload.get("error") if isinstance(payload, dict) else None
            safe = (
                error if isinstance(error, str) and re.fullmatch(r"[a-z_]{1,40}", error) else None
            )
            log.info("token exchange refused", extra={"fields": {"error": safe or "unknown"}})
            return JSONResponse({"error": safe or "invalid_grant"}, status_code=400)
        # Only the access token goes back to the page; refresh/ID tokens are dropped.
        return JSONResponse(
            {
                "access_token": payload["access_token"],
                "expires_in": payload.get("expires_in"),
            },
            headers={"Cache-Control": "no-store"},
        )

    return router
