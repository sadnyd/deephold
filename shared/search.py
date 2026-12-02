"""Search (Phase 5, D-040): `semantic_search` and `keyword_search` behind the MCP tools.

- Scope is applied inside the search: types and folder globs (`/x/**`) become Qdrant payload
  filters; anything else is resolved in Postgres to at most `MAX_SCOPE_DOCS` doc_ids.
- Hybrid = weighted Reciprocal Rank Fusion (k = 60) over the dense and BM25 candidate lists.
- exact / phrase / regex run in Postgres over `blocks.text` (trigram index).
- Every hit is checked against Neon before it is returned (live, latest version), so a stale or
  deleted point never shows.
"""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from shared.catalog import STATEMENT_TIMEOUT_MS, _base_where
from shared.db import transaction
from shared.embeddings import EmbeddingError
from shared.models import Scope
from shared.parsed import READABLE
from shared.scope import ScopeError, check_regex, decode_cursor, encode_cursor, like_escape
from shared.vectors import ScopeFilter, Scored, VectorStore, file_type

Mode = Literal["hybrid", "dense", "sparse"]
KeywordMode = Literal["bm25", "exact", "phrase", "regex"]
Level = Literal["chunk", "file"]

RRF_K = 60
CANDIDATES = 50
MAX_TOP_K = 50
MAX_OFFSET = 100
MAX_SCOPE_DOCS = 5000
# File level, no `min_score` given: a file needs a keyword match or a dense score this high
# (D-045; from sample queries on dev, unrelated queries topped out at 0.19). Provisional:
# retune with Phase 9 evals.
FILE_DENSE_FLOOR = 0.2
SNIPPET_CHARS = 240
_FOLDER_GLOB = re.compile(r"^(/(?:[^*?\[\]{}]+/)?)\*\*$")


def chunk_locator(base: str, payload: dict[str, Any]) -> str:
    """Locator that reads a chunk's whole text: `b:N` (+ `#from-to` for a piece of one long
    block) or `b:N-M` for a run of blocks (D-044)."""
    first, last = int(payload["block_from"]), int(payload["block_to"])
    loc = f"{base}/{payload['unit']}/b:{first}"
    if last > first:
        return f"{loc}-{last}"
    if payload.get("char_from") is not None and payload.get("char_to") is not None:
        loc += f"#{payload['char_from']}-{payload['char_to']}"
    return loc


def _first_term(query: str, text: str) -> str | None:
    """The first query word (3+ letters) found in `text`, to centre a keyword snippet on."""
    low = text.lower()
    for word in re.findall(r"\w{3,}", query.lower()):
        if word in low:
            return str(word)
    return None


class Scores(BaseModel):
    dense: float | None = None
    sparse: float | None = None
    fused: float | None = None


class Hit(BaseModel):
    locator: str
    blocks: list[int] | None = None  # [first, last] block of the chunk; the locator covers all
    doc_id: str
    path: str
    type: str
    version: int
    status: str
    unit: str | None = None
    section: str | None = None
    snippet: str
    passage: str | None = None  # file level: locator of the best-matching chunk
    scores: Scores | None = None


class SearchResult(BaseModel):
    query: str
    mode: str
    level: Level
    hits: list[Hit]
    next_cursor: str | None = None
    truncated: bool = False
    note: str | None = None


@dataclass(frozen=True)
class Candidate:
    key: str
    payload: dict[str, Any]
    dense: float | None = None
    sparse: float | None = None
    fused: float | None = None


def rrf(
    dense: list[Scored], sparse: list[Scored], w_dense: float, w_sparse: float, k: int = RRF_K
) -> list[Candidate]:
    """Weighted RRF; each method's raw score is kept. Ties keep dense order first."""
    acc: dict[str, dict[str, Any]] = {}
    for weight, hits, field in ((w_dense, dense, "dense"), (w_sparse, sparse, "sparse")):
        for rank, h in enumerate(hits, 1):
            row = acc.setdefault(h.id, {"payload": h.payload, "fused": 0.0, "first": rank})
            row[field] = h.score
            row["fused"] += weight / (k + rank)
    ordered = sorted(acc.items(), key=lambda kv: (-kv[1]["fused"], kv[1]["first"]))
    return [
        Candidate(
            key=key,
            payload=row["payload"],
            dense=row.get("dense"),
            sparse=row.get("sparse"),
            fused=round(row["fused"], 6),
        )
        for key, row in ordered
    ]


def snippet(text: str, at: int | None = None, needle: str | None = None) -> str:
    """About SNIPPET_CHARS around a match (at character `at`, or the first `needle`), or the
    start of the text. Whitespace is collapsed after cutting."""
    start = at if at is not None and at >= 0 else 0
    if at is None and needle:
        start = max(text.lower().find(needle.lower()), 0)
    lo = max(0, start - SNIPPET_CHARS // 3)
    hi = lo + SNIPPET_CHARS
    out = " ".join(text[lo:hi].split())
    return ("…" if lo > 0 else "") + out + ("…" if hi < len(text) else "")


def folder_prefixes(paths: list[str]) -> list[str] | None:
    """`/finance/**` -> `/finance/` when every glob is a plain folder glob; else None."""
    out = []
    for p in paths:
        m = _FOLDER_GLOB.match(p)
        if not m:
            return None
        out.append((m.group(1) or "/").lower())
    return out


def _offset(cursor: str | None, kind: str) -> int:
    if cursor is None:
        return 0
    data = decode_cursor(cursor, kind)
    offset = data.get("o")
    if not isinstance(offset, int) or not 0 <= offset <= MAX_OFFSET:
        raise ScopeError("invalid cursor")
    return offset


class SearchService:
    def __init__(
        self,
        database_url: str,
        store: VectorStore | None,
        embed_query: Callable[[str], list[float]] | None,
        workspace: str,
    ) -> None:
        self._url = database_url
        self.store = store
        self.embed_query = embed_query
        self.workspace = workspace

    # --- scope -----------------------------------------------------------------------------

    def scope_filter(self, scope: Scope | None) -> ScopeFilter:
        if scope is None:
            return ScopeFilter(self.workspace)
        if scope.doc_ids is not None and not scope.doc_ids:
            raise ScopeError("scope.doc_ids is empty; omit it to search everything")
        types = sorted({t.lower().lstrip(".") for t in scope.types}) if scope.types else None
        folders = folder_prefixes(list(scope.paths)) if scope.paths else None
        simple = not (scope.doc_ids or scope.filename or scope.status) and (
            scope.paths is None or folders is not None
        )
        if simple:
            return ScopeFilter(self.workspace, types=types, folders=folders)
        params: dict[str, Any] = {"cap": MAX_SCOPE_DOCS + 1}
        where = _base_where(self.workspace, scope, False, params)
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            # Only fixed fragments are interpolated; every value is a bound parameter.
            cur.execute(
                "SELECT d.doc_id FROM documents d JOIN document_versions v"  # noqa: S608
                " ON v.doc_id = d.doc_id AND v.version = d.latest_version"
                f" WHERE {' AND '.join(where)} LIMIT %(cap)s",
                params,
            )
            ids = [r["doc_id"] for r in cur.fetchall()]
        if len(ids) > MAX_SCOPE_DOCS:
            raise ScopeError(
                f"scope matches more than {MAX_SCOPE_DOCS} files; narrow it (folder, type, doc_ids)"
            )
        return ScopeFilter(self.workspace, doc_ids=ids)

    # --- hydration -------------------------------------------------------------------------

    def _live(self, doc_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Latest version and status of live files (deleted or missing ones are left out)."""
        if not doc_ids:
            return {}
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            cur.execute(
                """
                SELECT d.doc_id, d.path, d.name, d.latest_version, v.status
                FROM documents d JOIN document_versions v
                  ON v.doc_id = d.doc_id AND v.version = d.latest_version
                WHERE d.workspace_id = %(ws)s AND d.deleted_at IS NULL
                  AND d.doc_id = ANY(%(ids)s)
                """,
                {"ws": self.workspace, "ids": sorted(set(doc_ids))},
            )
            return {r["doc_id"]: r for r in cur.fetchall()}

    def _page(
        self,
        items: list[tuple[Hit, int]],
        offset: int,
        top_k: int,
        token_budget: int,
        kind: str,
        result: SearchResult,
    ) -> SearchResult:
        """Slice [offset, offset+top_k), stop at the token budget, set the cursor."""
        page = items[offset : offset + top_k]
        used, out = 0, list[Hit]()
        for hit, _ in page:
            cost = len(hit.model_dump_json()) // 4 + 1
            if out and used + cost > token_budget:
                result.truncated = True
                break
            used += cost
            out.append(hit)
        result.hits = out
        nxt = offset + len(out)
        if nxt < len(items) and nxt <= MAX_OFFSET:
            result.next_cursor = encode_cursor({"t": kind, "o": nxt})
        return result

    def _vector_hits(
        self, cands: list[Candidate], level: Level, mode: str
    ) -> list[tuple[Hit, int]]:
        live = self._live([str(c.payload.get("doc_id")) for c in cands])
        out: list[tuple[Hit, int]] = []
        for i, c in enumerate(cands):
            p = c.payload
            doc = live.get(str(p.get("doc_id")))
            if doc is None or doc["latest_version"] != p.get("version"):
                continue  # deleted, or a point from an older version not yet removed
            scores = Scores(
                dense=c.dense if mode != "sparse" else None,
                sparse=c.sparse if mode != "dense" else None,
                fused=c.fused if mode == "hybrid" else None,
            )
            base = f"{doc['doc_id']}@{doc['latest_version']}"
            if level == "file":
                hit = Hit(
                    locator=base,
                    doc_id=doc["doc_id"],
                    path=doc["path"],
                    type=file_type(doc["name"]),
                    version=doc["latest_version"],
                    status=doc["status"],
                    snippet=snippet(str(p.get("title") or doc["name"])),
                    scores=scores,
                )
            else:
                hit = Hit(
                    locator=chunk_locator(base, p),
                    blocks=[int(p["block_from"]), int(p["block_to"])],
                    doc_id=doc["doc_id"],
                    path=doc["path"],
                    type=file_type(doc["name"]),
                    version=doc["latest_version"],
                    status=doc["status"],
                    unit=str(p.get("unit_label") or p["unit"]),
                    section=str(p.get("context_header") or "") or None,
                    snippet=snippet(str(p.get("text") or "")),
                    scores=scores,
                )
            out.append((hit, i))
        return out

    # --- semantic --------------------------------------------------------------------------

    def semantic(
        self,
        query: str,
        mode: Mode = "hybrid",
        level: Level = "chunk",
        scope: Scope | None = None,
        top_k: int = 10,
        min_score: float | None = None,
        weights: dict[str, float] | None = None,
        cursor: str | None = None,
        token_budget: int = 4000,
    ) -> SearchResult:
        query = query.strip()
        if not query or len(query) > 1000:
            raise ScopeError("query must be 1-1000 characters")
        if self.store is None:
            raise ScopeError("search is not configured on this server")
        top_k = max(1, min(top_k, MAX_TOP_K))
        kind = f"sem:{mode}:{level}"
        offset = _offset(cursor, kind)
        w = {"dense": 1.0, "sparse": 1.0, **(weights or {})}
        if any(not 0 <= v <= 10 for v in w.values()) or set(w) - {"dense", "sparse"}:
            raise ScopeError("weights: `dense` and `sparse`, each 0-10")
        flt = self.scope_filter(scope)
        name = self.store.chunks if level == "chunk" else self.store.files
        limit = max(CANDIDATES, offset + top_k)
        note = None
        vector: list[float] | None = None
        dense: list[Scored] = []
        sparse: list[Scored] = []
        if mode in ("dense", "hybrid"):
            if self.embed_query is None:
                raise ScopeError("dense search is not configured; use mode=sparse")
            try:
                vector = self.embed_query(query)
                dense = self.store.search_dense(name, vector, flt, limit)
            except EmbeddingError as exc:
                if mode == "dense" or not exc.rate_limited:
                    raise ScopeError(
                        "the embedding service is busy; retry shortly or use mode=sparse"
                    ) from exc
                note = "dense search skipped (embedding rate limit); results are BM25 only"
        if mode in ("sparse", "hybrid"):
            sparse = self.store.search_bm25(name, query, flt, limit)
        if mode == "dense":
            cands = [Candidate(h.id, h.payload, dense=h.score) for h in dense]
        elif mode == "sparse":
            cands = [Candidate(h.id, h.payload, sparse=h.score) for h in sparse]
        else:
            cands = rrf(dense, sparse, w["dense"], w["sparse"])
        if min_score is not None:
            field = {"dense": "dense", "sparse": "sparse", "hybrid": "fused"}[mode]
            cands = [c for c in cands if (getattr(c, field) or 0) >= min_score]
        elif level == "file" and dense:
            kept = [c for c in cands if c.sparse is not None or (c.dense or 0) >= FILE_DENSE_FLOOR]
            if len(kept) < len(cands):
                hidden = (
                    f"{len(cands) - len(kept)} files matched only weakly by meaning and are "
                    "hidden; pass min_score=0 to see them"
                )
                note = f"{note}; {hidden}" if note else hidden
            cands = kept
        items = self._vector_hits(cands, level, mode)
        if level == "file":
            self._file_passages(items[offset : offset + top_k], query, vector)
        result = SearchResult(query=query, mode=mode, level=level, hits=[], note=note)
        return self._page(items, offset, top_k, token_budget, kind, result)

    def _file_passages(
        self, page: list[tuple[Hit, int]], query: str, vector: list[float] | None
    ) -> None:
        """Give each file hit its best-matching chunk: the snippet comes from that chunk's text
        and `passage` is its locator. A file found by keywords gets its best BM25 chunk, one
        found by meaning its best dense chunk (the query vector is reused). Best effort: on
        failure the title snippet stays."""
        if self.store is None or not page:
            return
        by_query: dict[str, list[Hit]] = {"bm25": [], "dense": []}
        for hit, _ in page:
            keyword = vector is None or (hit.scores is not None and hit.scores.sparse is not None)
            by_query["bm25" if keyword else "dense"].append(hit)
        for kind, hits in by_query.items():
            if not hits:
                continue
            q: list[float] | str = query if kind == "bm25" or vector is None else vector
            try:
                best = self.store.best_per_doc(
                    self.store.chunks,
                    q,
                    ScopeFilter(self.workspace, doc_ids=[h.doc_id for h in hits]),
                    len(hits),
                )
            except Exception as exc:  # the file hits are still right without passages
                logging.getLogger("shared.search").warning(
                    "file passages unavailable", extra={"fields": {"error": type(exc).__name__}}
                )
                return
            for hit in hits:
                found = best.get(hit.doc_id)
                if found is None or found.payload.get("version") != hit.version:
                    continue
                p = found.payload
                text = str(p.get("text") or "")
                hit.passage = chunk_locator(f"{hit.doc_id}@{hit.version}", p)
                hit.section = str(p.get("context_header") or "") or None
                hit.snippet = snippet(
                    text, needle=_first_term(query, text) if kind == "bm25" else None
                )

    # --- keyword ---------------------------------------------------------------------------

    def keyword(
        self,
        query: str,
        mode: KeywordMode = "bm25",
        level: Level = "chunk",
        scope: Scope | None = None,
        top_k: int = 10,
        cursor: str | None = None,
        token_budget: int = 4000,
    ) -> SearchResult:
        query = query.strip()
        if not query or len(query) > 500:
            raise ScopeError("query must be 1-500 characters")
        top_k = max(1, min(top_k, MAX_TOP_K))
        kind = f"kw:{mode}:{level}"
        offset = _offset(cursor, kind)
        result = SearchResult(query=query, mode=mode, level=level, hits=[])
        if mode == "bm25":
            if self.store is None:
                raise ScopeError("search is not configured on this server")
            name = self.store.chunks if level == "chunk" else self.store.files
            hits = self.store.search_bm25(
                name, query, self.scope_filter(scope), max(CANDIDATES, offset + top_k)
            )
            cands = [Candidate(h.id, h.payload, sparse=h.score) for h in hits]
            items = self._vector_hits(cands, level, "sparse")
            if level == "file":
                self._file_passages(items[offset : offset + top_k], query, None)
            return self._page(items, offset, top_k, token_budget, kind, result)
        return self._page(
            self._text_hits(query, mode, level, scope, offset + top_k + 1),
            offset,
            top_k,
            token_budget,
            kind,
            result,
        )

    def _text_hits(
        self, query: str, mode: KeywordMode, level: Level, scope: Scope | None, limit: int
    ) -> list[tuple[Hit, int]]:
        params: dict[str, Any] = {"limit": limit, "readable": list(READABLE)}
        where = _base_where(self.workspace, scope, False, params)
        # Match positions come from Postgres (under the statement timeout): a user regex never
        # runs in Python's backtracking engine.
        if mode == "exact":
            params["pat"] = f"%{like_escape(query)}%"
            params["q"] = query.lower()
            cond = "b.text ILIKE %(pat)s"
            pos = "strpos(lower(b.text), %(q)s) - 1"
        elif mode == "phrase":
            words = query.split()
            params["rx"] = r"\m" + r"\s+".join(re.escape(w) for w in words) + r"\M"
            params["pat"] = f"%{like_escape(words[0])}%"  # lets the trigram index narrow first
            cond = "b.text ILIKE %(pat)s AND b.text ~* %(rx)s"
            pos = "regexp_instr(b.text, %(rx)s, 1, 1, 0, 'i') - 1"
        else:
            params["rx"] = check_regex(query)
            cond = "b.text ~* %(rx)s"
            pos = "regexp_instr(b.text, %(rx)s, 1, 1, 0, 'i') - 1"
        distinct = "DISTINCT ON (d.path, d.doc_id)" if level == "file" else ""
        # Only fixed fragments are interpolated; every value is a bound parameter.
        sql = f"""
            SELECT {distinct} d.doc_id, d.path, d.name, d.latest_version, v.status,
                   u.unit_id, b.block_no, b.seq, b.section_label, b.text, {pos} AS pos
            FROM documents d
            JOIN document_versions v ON v.doc_id = d.doc_id AND v.version = d.latest_version
            JOIN blocks b ON b.doc_id = coalesce(v.dedup_of_doc_id, v.doc_id)
                         AND b.version = coalesce(v.dedup_of_version, v.version)
            JOIN units u ON u.doc_id = b.doc_id AND u.version = b.version AND u.ord = b.unit_ord
            WHERE {" AND ".join(where)} AND v.status = ANY(%(readable)s) AND {cond}
            ORDER BY d.path, d.doc_id, b.seq
            LIMIT %(limit)s
        """  # noqa: S608
        import psycopg

        try:
            with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
        except psycopg.errors.QueryCanceled as exc:
            raise ScopeError("the search took too long; use a longer or narrower query") from exc
        except psycopg.errors.InvalidRegularExpression as exc:
            raise ScopeError("this regex is not supported (Postgres POSIX syntax)") from exc
        out: list[tuple[Hit, int]] = []
        for i, r in enumerate(rows):
            base = f"{r['doc_id']}@{r['latest_version']}"
            out.append(
                (
                    Hit(
                        locator=f"{base}/{r['unit_id']}/b:{r['block_no']}",
                        doc_id=r["doc_id"],
                        path=r["path"],
                        type=file_type(r["name"]),
                        version=r["latest_version"],
                        status=r["status"],
                        unit=r["unit_id"],
                        section=r["section_label"],
                        snippet=snippet(str(r["text"]), at=int(r["pos"] or 0)),
                    ),
                    i,
                )
            )
        return out
