"""MCP file tools (Phase 3): `list_files`, `find_files`, `get_file` (read) and `upload_file`
(write; base64 content, size-capped, D-028); `delete_file` / `restore_file` (write, soft, D-029).

Each tool needs the `read` scope, validates its input with Pydantic, applies `scope` server-side
inside the SQL, paginates with an opaque cursor and stops early at the per-call token budget
(design.md "Result contract"). Database errors are logged and reported without detail.
"""

import base64
import binascii
import logging
import threading
from collections.abc import Callable
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as SdkToolError
from pydantic import Field, ValidationError

from api.caller import CallerToken
from api.upload_service import _blob_store, make_upload_service, wake_worker
from shared.catalog import Catalog, ListSort, MatchField, MatchMode
from shared.config import Settings
from shared.downloads import DOWNLOAD_TTL_S, DownloadError, DownloadLink, find_download, make_link
from shared.locator import Locator, LocatorError
from shared.models import DocId, Scope
from shared.parsed import DEFAULT_READ_TOKENS, MAX_WINDOW, Expand, ParsedReader
from shared.scope import ScopeError, clamp_budget
from shared.uploads import UploadError, UploadResult, UploadService
from shared.vectors import sync_deleted_flag

log = logging.getLogger("mcp.tools")

PageSize = Annotated[int, Field(ge=1, le=200, description="Items per page (1-200).")]
Cursor = Annotated[
    str | None,
    Field(max_length=1000, description="`next_cursor` from the previous page."),
]
TokenBudget = Annotated[
    int | None,
    Field(
        ge=200,
        le=20000,
        description="Max tokens in the result (default 4000). The page ends early when reached.",
    ),
]
ScopeArg = Annotated[Scope | None, Field(description="Optional pre-filter; omit for all files.")]


class ToolError(SdkToolError):
    """Raised on purpose; the SDK shows its message to the agent (other errors stay generic)."""


def make_catalog_factory(settings: Settings) -> Callable[[str], Catalog]:
    """`workspace -> Catalog`: every catalog is bound to the caller's workspace (D-043)."""

    def factory(workspace: str) -> Catalog:
        if settings.database_url is None:
            raise ToolError("the file catalog is not configured on this server")
        return Catalog(settings.database_url.get_secret_value(), workspace)

    return factory


async def _run[T](fn: Callable[[], T]) -> T:
    try:
        return await anyio.to_thread.run_sync(fn)
    except ToolError:
        raise
    except (ScopeError, DownloadError) as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        log.error("catalog call failed", extra={"fields": {"error": type(exc).__name__}})
        raise ToolError("the file catalog is unavailable; try again shortly") from exc


def register_file_tools(
    server: MCPServer[Any],
    settings: Settings,
    require_read: Callable[[], CallerToken],
    catalog_factory: Callable[[str], Catalog] | None = None,
) -> None:
    catalog = catalog_factory or make_catalog_factory(settings)

    def reader(workspace: str) -> ParsedReader:
        if settings.database_url is None:
            raise ToolError("the file catalog is not configured on this server")
        return ParsedReader(settings.database_url.get_secret_value(), workspace)

    @server.tool(
        name="list_files",
        title="List files",
        description=(
            "List files in the repository as file cards (id, path, type, version, status). "
            "Soft-deleted files are hidden unless `include_deleted` is true. "
            "Filter with `scope`; sort by path or most recently updated. Paginated: pass "
            "`next_cursor` back to continue."
        ),
    )
    async def list_files(
        scope: ScopeArg = None,
        sort: Annotated[ListSort, Field(description="`path` (A-Z) or `updated` (newest).")] = (
            "path"
        ),
        page_size: PageSize = 50,
        cursor: Cursor = None,
        token_budget: TokenBudget = None,
        include_deleted: Annotated[
            bool, Field(description="Also list soft-deleted files (to find one to restore).")
        ] = False,
    ) -> dict[str, Any]:
        ws = require_read().workspace
        page = await _run(
            lambda: catalog(ws).list_files(
                scope, sort, page_size, cursor, clamp_budget(token_budget), include_deleted
            )
        )
        return page.model_dump(mode="json")

    @server.tool(
        name="find_files",
        title="Find files by name",
        description=(
            "Find files by name or path. `match`: exact, prefix, glob (`*` within a folder, "
            "`**` across), regex (case-insensitive), or fuzzy (tolerates misspellings, best "
            "match first with a `score`). Name matching ignores case and treats _ - . and "
            "spaces alike. Combine with `scope` to narrow."
        ),
    )
    async def find_files(
        query: Annotated[str, Field(min_length=1, max_length=300)],
        match: MatchMode = "fuzzy",
        field: Annotated[
            MatchField, Field(description="Match against the file `name` or the full `path`.")
        ] = "name",
        scope: ScopeArg = None,
        page_size: PageSize = 20,
        cursor: Cursor = None,
        token_budget: TokenBudget = None,
    ) -> dict[str, Any]:
        ws = require_read().workspace
        page = await _run(
            lambda: catalog(ws).find_files(
                query, match, field, scope, page_size, cursor, clamp_budget(token_budget)
            )
        )
        return page.model_dump(mode="json")

    @server.tool(
        name="get_file",
        title="Get file",
        description=(
            "One file's card, its processing status and every version with size, hash, type "
            "and extracted file metadata (pages, title, author, language, OCR/encryption flags). "
            "Once parsed, `outline` lists the latest version's units (pages, slides, sheets, "
            "sections) with titles, headings and locators to pass to `read`; long outlines are "
            "paged with `outline_cursor`. Works for soft-deleted files too (`deleted: true`)."
        ),
    )
    async def get_file(
        doc_id: DocId,
        outline_cursor: Annotated[
            str | None,
            Field(max_length=20, description="`outline.next_cursor` from the previous call."),
        ] = None,
        token_budget: TokenBudget = None,
    ) -> dict[str, Any]:
        ws = require_read().workspace
        detail = await _run(lambda: catalog(ws).get_file(doc_id))
        if detail is None:
            raise ToolError(f"no file with doc_id {doc_id}")
        result = detail.model_dump(mode="json")
        if not detail.file.deleted:
            outline = await _run(
                lambda: reader(ws).outline(doc_id, outline_cursor, clamp_budget(token_budget))
            )
            result["outline"] = outline.model_dump(mode="json") if outline else None
        return result

    @server.tool(
        name="read",
        title="Read exact text",
        description=(
            "Read the exact text at a locator, e.g. `d_…@1/slide:7` (a unit), "
            "`d_…@1/page:3/b:4` (a block; `#start-end` selects characters) or "
            "`d_…@1/page:3/b:4-6` (a run of blocks). A search hit's locator reads its whole "
            "passage as is. Get locators from `get_file`'s outline or from search results. "
            "`expand`: `block` (default: the block or run asked for), "
            "`section` (the heading section of the block, or a run's first block; for slides "
            "the PowerPoint section or the slide), `unit` (the whole page/slide/sheet/section) "
            "or `doc`. `window` adds that "
            "many blocks before and after. Every block comes back with its own locator; when "
            "`max_tokens` is reached, `truncated` is true: call again with the same locator and "
            "expand plus `cursor` = `next_cursor` to continue. Quote text with its locator."
        ),
    )
    async def read(
        locator: Annotated[
            str | Locator,
            Field(description="Locator string (`d_…@version/unit/b:N` or `b:N-M`) or object."),
        ],
        expand: Expand = "block",
        window: Annotated[int, Field(ge=0, le=MAX_WINDOW)] = 0,
        max_tokens: Annotated[int, Field(ge=100, le=20000)] = DEFAULT_READ_TOKENS,
        cursor: Annotated[
            str | None,
            Field(max_length=20, description="`next_cursor` from a truncated read."),
        ] = None,
    ) -> dict[str, Any]:
        ws = require_read().workspace
        try:
            loc = Locator.parse(locator)
        except LocatorError as exc:
            raise ToolError(str(exc)) from exc
        result = await _run(lambda: reader(ws).read(loc, expand, window, max_tokens, cursor))
        return result.model_dump(mode="json", exclude_none=True)


def _decode_base64(content: str, max_bytes: int) -> bytes:
    """Strict base64 decode with the size limit checked before decoding."""
    text = "".join(content.split())  # tolerate line breaks
    if len(text) > (max_bytes + 2) // 3 * 4:
        raise ToolError(
            f"file is larger than the {max_bytes} byte limit for upload_file; "
            "use the REST upload API (POST /v1/uploads) for big files"
        )
    try:
        return base64.b64decode(text, validate=True)
    except binascii.Error as exc:
        raise ToolError("content_base64 is not valid base64") from exc


def register_upload_tool(
    server: MCPServer[Any],
    settings: Settings,
    require_write: Callable[[], CallerToken],
    service_factory: Callable[[Settings, str], UploadService] | None = None,
) -> None:
    max_bytes = settings.mcp_upload_max_bytes

    @server.tool(
        name="upload_file",
        title="Upload file",
        description=(
            "Store a file in Deephold at `path` (e.g. /finance/q1.pdf). Pass the bytes as "
            f"base64 in `content_base64` (up to {max_bytes // (1024 * 1024)} MB). Uploading to "
            "an existing path adds a new version; identical bytes already stored are reused. "
            "Returns doc_id, version and status; processing continues in the background (check "
            "with get_file). Needs the `write` scope."
        ),
    )
    async def upload_file(
        path: Annotated[str, Field(min_length=2, max_length=1024)],
        content_base64: Annotated[str, Field(description="The file's bytes, base64-encoded.")],
        mime_type: Annotated[
            str | None, Field(max_length=200, description="Optional, e.g. application/pdf.")
        ] = None,
    ) -> dict[str, Any]:
        access = require_write()
        body = _decode_base64(content_base64, max_bytes)
        actor = access.subject or "unknown"

        def run() -> UploadResult:
            svc = (service_factory or make_upload_service)(settings, access.workspace)
            return svc.upload_bytes(path, body, mime_type, actor)

        try:
            result = await anyio.to_thread.run_sync(run)
        except UploadError as exc:
            raise ToolError(exc.message) from exc
        except ValidationError as exc:  # e.g. a malformed mime type
            raise ToolError(f"invalid input: {exc.errors()[0]['msg']}") from exc
        except Exception as exc:
            log.error("upload_file failed", extra={"fields": {"error": type(exc).__name__}})
            raise ToolError("the upload service is unavailable; try again shortly") from exc
        if result.outcome in {"confirmed", "duplicate"}:
            # Fire and forget: a sleeping worker can take a minute to answer.
            threading.Thread(target=wake_worker, args=(settings,), daemon=True).start()
        return result.model_dump(mode="json")


def register_delete_tools(
    server: MCPServer[Any],
    settings: Settings,
    require_write: Callable[[], CallerToken],
    catalog_factory: Callable[[str], Catalog] | None = None,
) -> None:
    """Soft delete and restore (D-029). Nothing is erased: versions and stored bytes stay."""

    @server.tool(
        name="delete_file",
        title="Delete file (soft)",
        description=(
            "Soft-delete a file: it disappears from list_files and find_files, but every version "
            "and its bytes are kept and `restore_file` brings it back. Needs the `write` scope."
        ),
    )
    async def delete_file(doc_id: DocId) -> dict[str, Any]:
        access = require_write()
        catalog = catalog_factory or make_catalog_factory(settings)
        card = await _run(
            lambda: catalog(access.workspace).set_deleted(doc_id, access.subject or "unknown", True)
        )
        await anyio.to_thread.run_sync(lambda: sync_deleted_flag(settings, doc_id, True))
        return card.model_dump(mode="json")

    @server.tool(
        name="restore_file",
        title="Restore file",
        description=(
            "Undo `delete_file`. Fails if another live file now uses the same path. "
            "Find deleted files with list_files(include_deleted=true). Needs the `write` scope."
        ),
    )
    async def restore_file(doc_id: DocId) -> dict[str, Any]:
        access = require_write()
        catalog = catalog_factory or make_catalog_factory(settings)
        card = await _run(
            lambda: catalog(access.workspace).set_deleted(
                doc_id, access.subject or "unknown", False
            )
        )
        await anyio.to_thread.run_sync(lambda: sync_deleted_flag(settings, doc_id, False))
        threading.Thread(target=wake_worker, args=(settings,), daemon=True).start()
        return card.model_dump(mode="json")


def make_download(settings: Settings) -> Callable[[str, str, int | None], DownloadLink]:
    """`(workspace, doc_id, version) -> DownloadLink`, shared by the MCP tool and REST (D-042)."""

    def download(workspace: str, doc_id: str, version: int | None) -> DownloadLink:
        if settings.database_url is None:
            raise ToolError("the file catalog is not configured on this server")
        try:
            blobs = _blob_store(settings)
        except RuntimeError as exc:
            raise ToolError("file storage is not configured on this server") from exc
        target = find_download(settings.database_url.get_secret_value(), workspace, doc_id, version)
        return make_link(blobs.presign_get, target)

    return download


def register_download_tool(
    server: MCPServer[Any],
    settings: Settings,
    require_read: Callable[[], CallerToken],
    download: Callable[[str, str, int | None], DownloadLink] | None = None,
) -> None:
    get_link = download or make_download(settings)

    @server.tool(
        name="download_file",
        title="Download original file",
        description=(
            "Get a link to download a file's original bytes (latest version, or `version`). "
            f"The link works for {DOWNLOAD_TTL_S // 60} minutes without sign-in — fetch it "
            "right away and do not share it. Returns name, size, type and `sha256` to check "
            "the download (`verified: false` means the stored bytes were not checked yet). "
            "Deleted files must be restored first. To read text, prefer `read`."
        ),
    )
    async def download_file(
        doc_id: DocId,
        version: Annotated[int | None, Field(ge=1, le=2**31 - 1)] = None,
    ) -> dict[str, Any]:
        ws = require_read().workspace
        link = await _run(lambda: get_link(ws, doc_id, version))
        return link.model_dump(mode="json")
