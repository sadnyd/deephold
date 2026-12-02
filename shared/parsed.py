"""Reading parsed text (Phase 4, D-036): the `get_file` outline and MCP `read`.

Rows live in `units`/`blocks` keyed by the version that was parsed. A deduplicated version reads
through to its source's rows, but every locator returned names the version that was asked for.
All queries are limited to one workspace and refuse soft-deleted files.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from shared.catalog import STATEMENT_TIMEOUT_MS
from shared.db import transaction
from shared.locator import Locator
from shared.scope import ScopeError

Expand = Literal["block", "section", "unit", "doc"]
READABLE = ("parsed", "tagged", "chunked", "indexed")
MAX_READ_TOKENS = 20_000
DEFAULT_READ_TOKENS = 2_000
MAX_WINDOW = 50
ROW_CAP = 2_000
HEADING_CAP = 5_000


class ReadError(ScopeError):
    """Shown to the agent as is (bad locator, not parsed yet, deleted)."""


@dataclass(frozen=True)
class Target:
    doc_id: str  # as asked
    version: int
    path: str
    status: str
    src_doc: str  # where the rows are
    src_version: int


class ReadBlock(BaseModel):
    locator: str
    kind: str
    level: int | None = None
    section: str | None = None
    text: str
    cells: dict[str, Any] | None = None


class ReadResult(BaseModel):
    doc_id: str
    version: int
    path: str
    status: str
    expand: Expand
    blocks: list[ReadBlock]
    tokens: int
    truncated: bool
    next: str | None = None  # locator of the first block not returned
    next_cursor: str | None = None  # pass back with the same locator and expand to continue
    note: str | None = None


class OutlineHeading(BaseModel):
    level: int | None
    text: str
    locator: str


class OutlineUnit(BaseModel):
    unit: str
    locator: str
    title: str | None
    blocks: int
    tokens: int
    meta: dict[str, Any] = {}
    headings: list[OutlineHeading] = []


class Outline(BaseModel):
    version: int
    status: str
    units: list[OutlineUnit]
    next_cursor: str | None = None
    truncated: bool = False
    note: str | None = None


def assemble(
    rows: list[dict[str, Any]],
    target: Target,
    expand: Expand,
    max_tokens: int,
    char_range: tuple[int, int] | None,
    overflow: list[dict[str, Any]] | None = None,
) -> ReadResult:
    """Turn block rows (in seq order) into the result, stopping at the token budget. Always
    returns at least one block so a reader can make progress."""
    out: list[ReadBlock] = []
    used, nxt = 0, None
    pending: dict[str, Any] | None = None
    for r in rows:
        text: str = r["text"]
        loc = Locator(
            doc_id=target.doc_id,
            version=target.version,
            unit=r["unit_id"],
            block=f"b:{r['block_no']}",
        )
        if char_range is not None and len(rows) == 1:
            start, end = char_range[0], min(char_range[1], len(text))
            if start >= len(text):
                raise ReadError(f"char_range starts past the end of the block ({len(text)} chars)")
            text = text[start:end]
            loc = loc.model_copy(update={"char_range": (start, end)})
        cost = r["token_estimate"] if text is r["text"] else max(1, len(text) // 4)
        if out and used + cost > max_tokens:
            pending = r
            break
        used += cost
        out.append(
            ReadBlock(
                locator=loc.to_string(),
                kind=r["kind"],
                level=r["level"],
                section=r["section_label"],
                text=text,
                cells=r["cells"] if r["kind"] == "table" else None,
            )
        )
    if pending is None and overflow:
        pending = overflow[0]
    next_cursor = None
    if pending is not None:
        nxt = Locator(
            doc_id=target.doc_id,
            version=target.version,
            unit=pending["unit_id"],
            block=f"b:{pending['block_no']}",
        ).to_string()
        next_cursor = str(pending["seq"])
    note = None if out else "this part of the file has no text (blank or not yet OCR'd)"
    return ReadResult(
        doc_id=target.doc_id,
        version=target.version,
        path=target.path,
        status=target.status,
        expand=expand,
        blocks=out,
        tokens=used,
        truncated=nxt is not None,
        next=nxt,
        next_cursor=next_cursor,
        note=note,
    )


class ParsedReader:
    def __init__(self, database_url: str, workspace: str) -> None:
        self._url = database_url
        self.workspace = workspace

    @contextmanager
    def _cursor(self) -> Iterator[Any]:
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            yield cur

    def _target(self, cur: Any, doc_id: str, version: int | None) -> Target:
        cur.execute(
            """
            SELECT d.doc_id, v.version, d.path, d.deleted_at,
                   -- a copy reads the source's rows, so it is as readable as the source
                   -- (its own status can lag if it was created while the source was parsing)
                   coalesce(s.status, v.status) AS status,
                   coalesce(v.dedup_of_doc_id, v.doc_id) AS src_doc,
                   coalesce(v.dedup_of_version, v.version) AS src_version
            FROM documents d JOIN document_versions v
              ON v.doc_id = d.doc_id AND v.version = coalesce(%(version)s, d.latest_version)
            LEFT JOIN document_versions s
              ON s.doc_id = v.dedup_of_doc_id AND s.version = v.dedup_of_version
            WHERE d.workspace_id = %(ws)s AND d.doc_id = %(doc_id)s
            """,
            {"ws": self.workspace, "doc_id": doc_id, "version": version},
        )
        row = cur.fetchone()
        if row is None:
            raise ReadError(
                f"no file {doc_id}" + (f" with version {version}" if version is not None else "")
            )
        if row["deleted_at"] is not None:
            raise ReadError(f"{doc_id} is deleted; restore_file it to read it")
        return Target(
            doc_id=row["doc_id"],
            version=row["version"],
            path=row["path"],
            status=row["status"],
            src_doc=row["src_doc"],
            src_version=row["src_version"],
        )

    # --- outline ---------------------------------------------------------------------------

    def outline(self, doc_id: str, cursor: str | None, token_budget: int) -> Outline | None:
        """Units with titles and headings for the latest version; None if not parsed yet."""
        start = 0
        if cursor is not None:
            if not re.fullmatch(r"[0-9]{1,9}", cursor):
                raise ReadError("invalid outline_cursor")
            start = int(cursor)
        with self._cursor() as cur:
            t = self._target(cur, doc_id, None)
            if t.status not in READABLE:
                return None
            key = {"doc": t.src_doc, "ver": t.src_version, "start": start}
            cur.execute(
                """
                SELECT ord, unit_id, title, block_count, token_estimate, meta
                FROM units WHERE doc_id = %(doc)s AND version = %(ver)s AND ord > %(start)s
                ORDER BY ord LIMIT 500
                """,
                key,
            )
            units = cur.fetchall()
            cur.execute(
                """
                SELECT b.unit_ord, b.block_no, b.level, b.text
                FROM blocks b
                WHERE b.doc_id = %(doc)s AND b.version = %(ver)s AND b.unit_ord > %(start)s
                  AND b.unit_ord <= %(start)s + 500 AND b.kind = 'heading'
                ORDER BY b.seq LIMIT %(head_cap)s
                """,
                {**key, "head_cap": HEADING_CAP},
            )
            head_rows = cur.fetchall()
            heads: dict[int, list[dict[str, Any]]] = {}
            for h in head_rows:
                heads.setdefault(h["unit_ord"], []).append(h)
        out: list[OutlineUnit] = []
        used, next_cursor = 0, None
        for u in units:
            item = OutlineUnit(
                unit=u["unit_id"],
                locator=f"{t.doc_id}@{t.version}/{u['unit_id']}",
                title=u["title"],
                blocks=u["block_count"],
                tokens=u["token_estimate"],
                meta={k: v for k, v in (u["meta"] or {}).items() if k != "ppt_section"}
                | (
                    {"section": u["meta"]["ppt_section"]}
                    if (u["meta"] or {}).get("ppt_section")
                    else {}
                ),
                headings=[
                    OutlineHeading(
                        level=h["level"],
                        text=h["text"][:200],
                        locator=f"{t.doc_id}@{t.version}/{u['unit_id']}/b:{h['block_no']}",
                    )
                    for h in heads.get(u["ord"], [])
                    if h["text"].strip() != (u["title"] or "").strip()
                ],
            )
            cost = len(item.model_dump_json()) // 4 + 1
            if out and used + cost > token_budget:
                next_cursor = str(units[len(out) - 1]["ord"])
                break
            used += cost
            out.append(item)
        if next_cursor is None and len(units) == 500:
            next_cursor = str(units[-1]["ord"])
        return Outline(
            version=t.version,
            status=t.status,
            units=out,
            next_cursor=next_cursor,
            truncated=next_cursor is not None,
            note=(
                "no units: the parser found no text in this file"
                if not out
                else f"only the first {HEADING_CAP} headings are listed on this page"
                if len(head_rows) >= HEADING_CAP
                else None
            ),
        )

    # --- read ------------------------------------------------------------------------------

    def read(
        self,
        locator: Locator,
        expand: Expand,
        window: int,
        max_tokens: int,
        cursor: str | None = None,
    ) -> ReadResult:
        """`cursor` (a previous result's `next_cursor`, with the same locator and expand)
        continues a truncated read."""
        start_seq = 0
        if cursor is not None:
            if not re.fullmatch(r"[0-9]{1,9}", cursor):
                raise ReadError("invalid cursor; pass `next_cursor` from the previous read")
            start_seq = int(cursor)
        window = max(0, min(window, MAX_WINDOW))
        max_tokens = max(100, min(max_tokens, MAX_READ_TOKENS))
        with self._cursor() as cur:
            t = self._target(cur, locator.doc_id, locator.version)
            if t.status not in READABLE:
                raise ReadError(
                    f"{t.doc_id}@{t.version} is not parsed yet (status: {t.status}); "
                    "try again shortly"
                )
            key: dict[str, Any] = {"doc": t.src_doc, "ver": t.src_version}
            lo, hi, expand, unit_ord = self._range(cur, key, locator, expand)
            if lo is None or hi is None:
                return assemble([], t, expand, max_tokens, None)
            cur.execute(
                """
                SELECT u.unit_id, b.block_no, b.seq, b.kind, b.level, b.section_label,
                       b.text, b.cells, b.token_estimate
                FROM blocks b JOIN units u
                  ON u.doc_id = b.doc_id AND u.version = b.version AND u.ord = b.unit_ord
                WHERE b.doc_id = %(doc)s AND b.version = %(ver)s
                  AND b.seq BETWEEN %(lo)s AND %(hi)s
                  -- A unit's seqs can interleave with another's (the parser may return to an
                  -- earlier page), so block and unit reads keep to their unit; `window`
                  -- neighbours outside the range may come from any unit.
                  AND (%(ord)s::int IS NULL OR b.unit_ord = %(ord)s
                       OR b.seq < %(core_lo)s OR b.seq > %(core_hi)s)
                ORDER BY b.seq LIMIT %(cap)s
                """,
                {
                    **key,
                    "lo": max(1, lo - window, start_seq),
                    "hi": hi + window,
                    "ord": unit_ord,
                    "core_lo": lo,
                    "core_hi": hi,
                    "cap": ROW_CAP + 1,  # one extra row tells us there is more
                },
            )
            rows = cur.fetchall()
        char_range = (
            locator.char_range if expand == "block" and window == 0 and not start_seq else None
        )
        return assemble(rows[:ROW_CAP], t, expand, max_tokens, char_range, rows[ROW_CAP:])

    def _range(
        self, cur: Any, key: dict[str, Any], loc: Locator, expand: Expand
    ) -> tuple[int | None, int | None, Expand, int | None]:
        """The [lo, hi] block seq range to return, the effective expand, and the unit ord the
        range must stay in (`block` and `unit` reads; None when it may cross units)."""
        if loc.unit is None:
            expand = "doc"
        elif loc.block is None and expand == "block":
            expand = "unit"
        if expand == "doc":
            cur.execute(
                "SELECT min(seq) AS lo, max(seq) AS hi FROM blocks"
                " WHERE doc_id = %(doc)s AND version = %(ver)s",
                key,
            )
            r = cur.fetchone()
            return r["lo"], r["hi"], expand, None
        cur.execute(
            """
            SELECT ord, kind, meta,
                   (SELECT min(seq) FROM blocks b WHERE b.doc_id = u.doc_id
                      AND b.version = u.version AND b.unit_ord = u.ord) AS lo,
                   (SELECT max(seq) FROM blocks b WHERE b.doc_id = u.doc_id
                      AND b.version = u.version AND b.unit_ord = u.ord) AS hi
            FROM units u WHERE doc_id = %(doc)s AND version = %(ver)s AND unit_id = %(unit)s
            """,
            {**key, "unit": loc.unit},
        )
        unit = cur.fetchone()
        if unit is None:
            raise ReadError(f"{loc.doc_id}@{loc.version} has no unit {loc.unit}")
        block = None
        if loc.block is not None:
            cur.execute(
                "SELECT seq, kind, level, section_seq FROM blocks WHERE doc_id = %(doc)s"
                " AND version = %(ver)s AND unit_ord = %(ord)s AND block_no = %(no)s",
                {**key, "ord": unit["ord"], "no": loc.block_no},
            )
            block = cur.fetchone()
            if block is None:
                raise ReadError(f"{loc.unit} has no block {loc.block}")
        last_seq = block["seq"] if block is not None else None
        if block is not None and loc.block_last != loc.block_no:
            cur.execute(
                "SELECT seq FROM blocks WHERE doc_id = %(doc)s AND version = %(ver)s"
                " AND unit_ord = %(ord)s AND block_no = %(no)s",
                {**key, "ord": unit["ord"], "no": loc.block_last},
            )
            last = cur.fetchone()
            if last is None:
                raise ReadError(f"{loc.unit} has no block b:{loc.block_last}")
            last_seq = last["seq"]
        if expand == "block" and block is not None:
            return block["seq"], last_seq, expand, unit["ord"]
        if expand == "unit":
            return unit["lo"], unit["hi"], expand, unit["ord"]
        # expand == "section"
        if unit["kind"] == "slide":
            section = (unit["meta"] or {}).get("ppt_section")
            if not section:
                return unit["lo"], unit["hi"], expand, unit["ord"]
            cur.execute(
                """
                SELECT min(b.seq) AS lo, max(b.seq) AS hi
                FROM units u JOIN blocks b
                  ON b.doc_id = u.doc_id AND b.version = u.version AND b.unit_ord = u.ord
                WHERE u.doc_id = %(doc)s AND u.version = %(ver)s
                  AND u.meta ->> 'ppt_section' = %(section)s
                """,
                {**key, "section": section},
            )
            r = cur.fetchone()
            return r["lo"], r["hi"], expand, None
        anchor = block["seq"] if block is not None else unit["lo"]
        if anchor is None:  # a unit with no blocks
            return None, None, expand, None
        cur.execute(
            """
            SELECT h.seq, h.level FROM blocks a JOIN blocks h
              ON h.doc_id = a.doc_id AND h.version = a.version AND h.seq = a.section_seq
            WHERE a.doc_id = %(doc)s AND a.version = %(ver)s AND a.seq = %(anchor)s
            """,
            {**key, "anchor": anchor},
        )
        heading = cur.fetchone()
        if heading is None:  # no governing heading (sheets, headless pages, preamble): the unit
            return unit["lo"], unit["hi"], expand, unit["ord"]
        cur.execute(
            """
            SELECT coalesce(
              (SELECT min(seq) - 1 FROM blocks
                WHERE doc_id = %(doc)s AND version = %(ver)s AND kind = 'heading'
                  AND seq > %(hseq)s AND level <= %(hlevel)s),
              (SELECT max(seq) FROM blocks WHERE doc_id = %(doc)s AND version = %(ver)s)
            ) AS hi
            """,
            {**key, "hseq": heading["seq"], "hlevel": heading["level"]},
        )
        return heading["seq"], cur.fetchone()["hi"], expand, None
