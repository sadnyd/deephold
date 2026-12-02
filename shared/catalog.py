"""Catalog for the file tools: `list_files`, `find_files`, `get_file`, soft delete/restore.

Query builders are pure (`build_*` return SQL + bound params) and unit-tested; `Catalog` runs them
against Neon. Every query is limited to one workspace, hides soft-deleted files unless asked, and
never shows a document whose first upload is not confirmed (`latest_version = 0`).
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from shared.db import transaction
from shared.models import FileCard, FileDetail, Page, Scope, VersionInfo
from shared.scope import (
    ScopeError,
    check_regex,
    decode_cursor,
    encode_cursor,
    file_type,
    fit_budget,
    glob_to_regex,
    like_escape,
    normalize_name,
    scope_where,
)

DEFAULT_WORKSPACE = "default"
MAX_PAGE_SIZE = 200
STATEMENT_TIMEOUT_MS = 5000
FUZZY_MIN_SCORE = 0.2

ListSort = Literal["path", "updated"]
MatchMode = Literal["exact", "prefix", "glob", "regex", "fuzzy"]
MatchField = Literal["name", "path"]

_CARD_COLUMNS = """
    d.doc_id, d.path, d.name, d.latest_version, v.status, v.size_bytes, v.uploaded_at,
    d.updated_at, d.deleted_at IS NOT NULL AS deleted
"""
_FROM = """
    FROM documents d
    JOIN document_versions v ON v.doc_id = d.doc_id AND v.version = d.latest_version
"""


class FileNotFound(ScopeError):
    """No such file in this workspace."""


class PathInUse(ScopeError):
    """Restoring would give two live files the same path."""


@dataclass(frozen=True)
class Query:
    sql: str
    params: dict[str, Any]


def _base_where(
    workspace: str, scope: Scope | None, include_deleted: bool, params: dict[str, Any]
) -> list[str]:
    params["ws"] = workspace
    where = ["d.workspace_id = %(ws)s", "d.latest_version > 0"]
    if not include_deleted:
        where.append("d.deleted_at IS NULL")
    return where + scope_where(scope, params)


def _page_size(page_size: int) -> int:
    return max(1, min(page_size, MAX_PAGE_SIZE))


def build_list_files(
    *,
    workspace: str,
    scope: Scope | None,
    sort: ListSort,
    page_size: int,
    cursor: str | None,
    include_deleted: bool = False,
) -> Query:
    params: dict[str, Any] = {}
    where = _base_where(workspace, scope, include_deleted, params)
    if cursor:
        c = decode_cursor(cursor, f"list:{sort}")
        if not isinstance(c.get("k"), str) or not isinstance(c.get("id"), str):
            raise ScopeError("invalid cursor")
        if sort == "updated":
            try:  # a forged non-timestamp key must be a 400, not a database cast error
                datetime.fromisoformat(c["k"])
            except ValueError as exc:
                raise ScopeError("invalid cursor") from exc
        params["ck"], params["cid"] = c["k"], c["id"]
        if sort == "path":
            where.append("(d.path, d.doc_id) > (%(ck)s, %(cid)s)")
        else:
            where.append("(d.updated_at, d.doc_id) < (%(ck)s::timestamptz, %(cid)s)")
    order = "d.path, d.doc_id" if sort == "path" else "d.updated_at DESC, d.doc_id DESC"
    params["limit"] = _page_size(page_size) + 1  # one extra row tells us there is a next page
    # Only fixed fragments are interpolated; every value is a bound parameter.
    sql = (
        f"SELECT {_CARD_COLUMNS}, NULL::float8 AS score {_FROM}"
        f" WHERE {' AND '.join(where)} ORDER BY {order} LIMIT %(limit)s"
    )
    return Query(sql, params)


def build_find_files(
    *,
    workspace: str,
    query: str,
    match: MatchMode,
    field: MatchField,
    scope: Scope | None,
    page_size: int,
    cursor: str | None,
) -> Query:
    query = query.strip()
    if not query or len(query) > 300:
        raise ScopeError("query must be 1-300 characters")
    params: dict[str, Any] = {}
    where = _base_where(workspace, scope, False, params)
    column = "d.name_norm" if field == "name" else "lower(d.path)"
    raw_column = "d.name" if field == "name" else "d.path"
    score = "NULL::float8"
    order = "d.path, d.doc_id"

    if match == "exact":
        params["q"] = normalize_name(query) if field == "name" else query.lower()
        where.append(f"{column} = %(q)s")
    elif match == "prefix":
        prefix = normalize_name(query) if field == "name" else query.lower()
        params["q"] = like_escape(prefix) + "%"
        where.append(f"{column} LIKE %(q)s")
    elif match == "glob":
        params["q"] = glob_to_regex(query)
        where.append(f"{raw_column} ~* %(q)s")
    elif match == "regex":
        params["q"] = check_regex(query)
        where.append(f"{raw_column} ~* %(q)s")
    else:  # fuzzy: trigram similarity, best match first
        params["q"] = normalize_name(query) if field == "name" else query.lower()
        params["min_score"] = FUZZY_MIN_SCORE
        score = f"greatest(similarity({column}, %(q)s), word_similarity(%(q)s, {column}))"
        where.append(f"{score} >= %(min_score)s")
        order = "score DESC, d.path, d.doc_id"

    offset = 0
    if cursor:
        c = decode_cursor(cursor, f"find:{match}:{field}")
        if c.get("q") != query or not isinstance(c.get("o"), int) or c["o"] < 0:
            raise ScopeError("cursor belongs to a different query")
        offset = c["o"]
    params["limit"] = _page_size(page_size) + 1
    params["offset"] = offset
    sql = (
        f"SELECT {_CARD_COLUMNS}, {score} AS score {_FROM}"
        f" WHERE {' AND '.join(where)} ORDER BY {order} LIMIT %(limit)s OFFSET %(offset)s"
    )
    return Query(sql, params)


def row_to_card(row: dict[str, Any]) -> FileCard:
    return FileCard(
        doc_id=row["doc_id"],
        path=row["path"],
        name=row["name"],
        type=file_type(row["name"]),
        version=row["latest_version"],
        status=row["status"],
        size_bytes=row["size_bytes"],
        uploaded_at=row["uploaded_at"],
        updated_at=row["updated_at"],
        deleted=bool(row["deleted"]),
        score=None if row["score"] is None else round(float(row["score"]), 4),
    )


def page_from_rows(
    rows: list[dict[str, Any]],
    page_size: int,
    budget: int,
    next_cursor: Callable[[FileCard, int], str],
) -> Page:
    """Cards for one page, cut by page size and then by token budget.

    `next_cursor(last_card, items_returned)` builds the cursor after the last returned card.
    """
    size = _page_size(page_size)
    cards = [row_to_card(r) for r in rows[:size]]
    kept, truncated = fit_budget(cards, budget)
    more = truncated or len(rows) > size
    return Page(
        items=kept,
        next_cursor=next_cursor(kept[-1], len(kept)) if more and kept else None,
        truncated=truncated,
    )


def _iso(value: datetime) -> str:
    return value.isoformat()


class Catalog:
    """Runs catalog queries on Neon. One short connection per call (pooled endpoint)."""

    def __init__(self, database_url: str, workspace: str) -> None:
        self._url = database_url
        self.workspace = workspace

    @contextmanager
    def _cursor(self) -> Iterator[Any]:
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            yield cur

    def _rows(self, q: Query) -> list[dict[str, Any]]:
        import psycopg

        # Pipelined transaction: errors surface when results are read or at commit, so the
        # whole block is inside the try.
        try:
            with self._cursor() as cur:
                cur.execute(q.sql, q.params)
                return list(cur.fetchall())
        except psycopg.errors.InvalidRegularExpression as exc:
            raise ScopeError("invalid regex for the database") from exc
        except psycopg.errors.QueryCanceled as exc:
            raise ScopeError("query took too long; narrow the scope or pattern") from exc

    def list_files(
        self,
        scope: Scope | None,
        sort: ListSort,
        page_size: int,
        cursor: str | None,
        budget: int,
        include_deleted: bool = False,
    ) -> Page:
        q = build_list_files(
            workspace=self.workspace,
            scope=scope,
            sort=sort,
            page_size=page_size,
            cursor=cursor,
            include_deleted=include_deleted,
        )

        def nxt(card: FileCard, _: int) -> str:
            key = card.path if sort == "path" else _iso(card.updated_at)
            return encode_cursor({"t": f"list:{sort}", "k": key, "id": card.doc_id})

        return page_from_rows(self._rows(q), page_size, budget, nxt)

    def find_files(
        self,
        query: str,
        match: MatchMode,
        field: MatchField,
        scope: Scope | None,
        page_size: int,
        cursor: str | None,
        budget: int,
    ) -> Page:
        q = build_find_files(
            workspace=self.workspace,
            query=query,
            match=match,
            field=field,
            scope=scope,
            page_size=page_size,
            cursor=cursor,
        )
        offset = int(q.params["offset"])

        def nxt(_: FileCard, returned: int) -> str:
            return encode_cursor(
                {"t": f"find:{match}:{field}", "q": query.strip(), "o": offset + returned}
            )

        return page_from_rows(self._rows(q), page_size, budget, nxt)

    def get_file(self, doc_id: str) -> FileDetail | None:
        params: dict[str, Any] = {"doc_id": doc_id}
        where = _base_where(self.workspace, None, True, params)
        where.append("d.doc_id = %(doc_id)s")
        card_sql = (
            f"SELECT {_CARD_COLUMNS}, NULL::float8 AS score {_FROM} WHERE {' AND '.join(where)}"
        )
        versions_sql = """
            SELECT version, status, size_bytes, sha256, coalesce(mime_detected, mime_declared)
                   AS mime_type, uploaded_at, failed_stage, error, dedup_of_doc_id,
                   dedup_of_version, file_meta
            FROM document_versions
            WHERE doc_id = %(doc_id)s AND status <> 'pending_upload'
            ORDER BY version DESC
        """
        with self._cursor() as cur:
            cur.execute(card_sql, params)
            row = cur.fetchone()
            if row is None:
                return None
            cur.execute(versions_sql, {"doc_id": doc_id})
            versions = [
                VersionInfo(
                    version=v["version"],
                    status=v["status"],
                    size_bytes=v["size_bytes"],
                    sha256=v["sha256"],
                    mime_type=v["mime_type"],
                    uploaded_at=v["uploaded_at"],
                    failed_stage=v["failed_stage"],
                    error=v["error"],
                    duplicate_of=(
                        f"{v['dedup_of_doc_id']}@{v['dedup_of_version']}"
                        if v["dedup_of_doc_id"]
                        else None
                    ),
                    file_meta=v["file_meta"] or {},
                )
                for v in cur.fetchall()
            ]
        return FileDetail(file=row_to_card(row), versions=versions)

    def set_deleted(self, doc_id: str, actor: str, deleted: bool) -> FileCard:
        """Soft-delete or restore a file (D-029). Idempotent; bytes and versions are kept.

        Raises FileNotFound for unknown ids and PathInUse when restoring onto a path that a live
        file now holds.
        """
        import psycopg

        params = {"doc_id": doc_id, "ws": self.workspace, "actor": actor}
        if deleted:
            change = (
                "UPDATE documents SET deleted_at = now(), deleted_by = %(actor)s,"
                " updated_at = now() WHERE doc_id = %(doc_id)s AND workspace_id = %(ws)s"
                " AND latest_version > 0 AND deleted_at IS NULL"
            )
        else:
            change = (
                "UPDATE documents SET deleted_at = NULL, deleted_by = NULL, updated_at = now()"
                " WHERE doc_id = %(doc_id)s AND workspace_id = %(ws)s"
                " AND latest_version > 0 AND deleted_at IS NOT NULL"
            )
        where = _base_where(self.workspace, None, True, params)
        where.append("d.doc_id = %(doc_id)s")
        card_sql = (
            f"SELECT {_CARD_COLUMNS}, NULL::float8 AS score {_FROM} WHERE {' AND '.join(where)}"
        )
        try:
            with self._cursor() as cur:
                cur.execute(change, params)
                if not deleted:
                    # Re-index on restore: points may be missing if the file was deleted while
                    # its index job was queued (Phase 5). Re-indexing is idempotent.
                    cur.execute(
                        """
                        INSERT INTO ingestion_jobs (doc_id, version, stage)
                        SELECT v.doc_id, v.version, 'index'
                        FROM documents d JOIN document_versions v
                          ON v.doc_id = d.doc_id AND v.version = d.latest_version
                        WHERE d.doc_id = %(doc_id)s AND d.workspace_id = %(ws)s
                          AND d.deleted_at IS NULL AND v.status IN ('chunked', 'indexed')
                        ON CONFLICT (doc_id, version, stage) DO UPDATE
                        SET status = 'queued', attempts = 0, run_after = now(),
                            last_error = NULL, locked_by = NULL, locked_at = NULL,
                            updated_at = now()
                        WHERE ingestion_jobs.status <> 'running'
                        """,
                        params,
                    )
                cur.execute(card_sql, params)
                row = cur.fetchone()
        except psycopg.errors.UniqueViolation as exc:  # documents_live_path_uq
            raise PathInUse(
                "another file now uses this path; delete it first, then restore this one"
            ) from exc
        if row is None:
            raise FileNotFound(f"no file with doc_id {doc_id}")
        return row_to_card(row)
