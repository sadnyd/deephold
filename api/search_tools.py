"""MCP content search tools (Phase 5, D-040): `semantic_search` and `keyword_search`.

Both need the `read` scope, take the shared `scope` pre-filter, page with an opaque cursor and stop
at the per-call token budget. Hits carry a locator to pass to `read`.
"""

from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from api.file_tools import Cursor, ScopeArg, TokenBudget, ToolError, _run
from shared.config import Settings
from shared.embeddings import QueryCache, VoyageClient, shared_limiter
from shared.scope import clamp_budget
from shared.search import KeywordMode, Level, Mode, SearchService
from shared.vectors import VectorStore

TopK = Annotated[int, Field(ge=1, le=50, description="Hits per page (1-50).")]
LevelArg = Annotated[
    Level, Field(description="`chunk` (passages, default) or `file` (best files).")
]


def make_search_factory(
    settings: Settings, query_wait_s: float = 25.0
) -> Callable[[], SearchService]:
    state: dict[str, Any] = {}

    def factory() -> SearchService:
        if settings.database_url is None:
            raise ToolError("the file catalog is not configured on this server")
        if "service" in state:
            return state["service"]  # type: ignore[no-any-return]
        url = settings.database_url.get_secret_value()
        store = None
        if settings.qdrant_url and settings.qdrant_api_key is not None:
            store = VectorStore(settings)
        embed = None
        if settings.voyage_api_key is not None:
            voyage = VoyageClient(
                settings.voyage_api_key.get_secret_value(),
                settings.voyage_model,
                shared_limiter(settings.voyage_rpm, settings.voyage_tpm),
            )
            cache = QueryCache(url)

            def embed(text: str) -> list[float]:
                cached = cache.get(voyage.model, voyage.dims, text)
                if cached is not None:
                    return cached
                vector = voyage.embed_query(text, max_wait_s=query_wait_s)
                cache.put(voyage.model, voyage.dims, text, vector)
                return vector

        state["service"] = SearchService(url, store, embed)
        return state["service"]  # type: ignore[no-any-return]

    return factory


def register_search_tools(
    server: MCPServer[Any],
    settings: Settings,
    require_read: Callable[[], object],
    search_factory: Callable[[], SearchService] | None = None,
) -> None:
    search = search_factory or make_search_factory(settings)

    @server.tool(
        name="semantic_search",
        title="Search by meaning",
        description=(
            "Find passages (or files with `level=file`) by meaning. `mode`: `hybrid` (default: "
            "dense + BM25 fused with weighted RRF), `dense` (same meaning, other words) or "
            "`sparse` (BM25 keywords). Every hit has a `locator` for `read`, a snippet, file "
            "fields and per-method `scores`. Narrow with `scope` (folders, types, doc_ids, "
            'file name). `weights` tunes hybrid, e.g. {"dense": 1, "sparse": 2}; '
            "`min_score` drops weak hits (on the mode's own score)."
        ),
    )
    async def semantic_search(
        query: Annotated[str, Field(min_length=1, max_length=1000)],
        mode: Mode = "hybrid",
        level: LevelArg = "chunk",
        scope: ScopeArg = None,
        top_k: TopK = 10,
        min_score: Annotated[float | None, Field(ge=0)] = None,
        weights: Annotated[
            dict[str, float] | None,
            Field(description='Hybrid weights: {"dense": 0-10, "sparse": 0-10}.'),
        ] = None,
        cursor: Cursor = None,
        token_budget: TokenBudget = None,
    ) -> dict[str, Any]:
        require_read()
        result = await _run(
            lambda: search().semantic(
                query,
                mode,
                level,
                scope,
                top_k,
                min_score,
                weights,
                cursor,
                clamp_budget(token_budget),
            )
        )
        return result.model_dump(mode="json", exclude_none=True)

    @server.tool(
        name="keyword_search",
        title="Search by keywords",
        description=(
            "Find text by words. `mode`: `bm25` (ranked keywords, default), `exact` (substring, "
            "any case — use for IDs and codes like PO-48213), `phrase` (whole words in order) or "
            "`regex` (case-insensitive). `level=file` returns one hit per file. Hits have a "
            "`locator` for `read` and a snippet around the match. Narrow with `scope`."
        ),
    )
    async def keyword_search(
        query: Annotated[str, Field(min_length=1, max_length=500)],
        mode: KeywordMode = "bm25",
        level: LevelArg = "chunk",
        scope: ScopeArg = None,
        top_k: TopK = 10,
        cursor: Cursor = None,
        token_budget: TokenBudget = None,
    ) -> dict[str, Any]:
        require_read()
        result = await _run(
            lambda: search().keyword(
                query, mode, level, scope, top_k, cursor, clamp_budget(token_budget)
            )
        )
        return result.model_dump(mode="json", exclude_none=True)
