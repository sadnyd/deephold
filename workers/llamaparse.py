"""LlamaParse fallback (D-014, D-036): OCR for pages Xberg finds blank, and whole PDFs Xberg
cannot read. Plain HTTP against the v2 API (no SDK):

1. `POST /api/v2/parse/upload` — multipart `file` + `configuration` (JSON: tier, version,
   `page_ranges.target_pages` as 1-based "1,3,5-8")
2. `GET /api/v2/parse/{id}` until `job.status` is COMPLETED / FAILED / CANCELLED
3. `GET /api/v2/parse/{id}?expand=items` — `items.pages[]` with typed items

Items are turned into the same node shape Xberg produces, so stage 2 maps both the same way.
Credits are reserved in Neon before the call (`llamaparse_usage`); the caller does that.
"""

import json
import time
from collections.abc import Callable
from typing import Any

import httpx

from workers.stage2 import Node, OcrOutcome

BASE_URL = "https://api.cloud.llamaindex.ai"
CREDITS_PER_PAGE = {"fast": 1, "cost_effective": 3, "agentic": 10, "agentic_plus": 25}
POLL_S = 3.0
JOB_TIMEOUT_S = 240.0
HTTP_TIMEOUT_S = 30.0
# Worst case per call: upload + polling + result ~ 330 s; with Xberg (130 s) and B2 I/O a
# parse job stays well inside the 900 s job lease (workers/jobs.py LEASE_S).


class LlamaParseError(Exception):
    """The job failed or timed out. `retryable` is False when sending it again cannot help."""

    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


def page_ranges(pages: list[int]) -> str:
    """[1, 2, 3, 7] -> "1-3,7" (1-based, no duplicates)."""
    out: list[str] = []
    ordered = sorted(set(pages))
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        out.append(str(ordered[i]) if i == j else f"{ordered[i]}-{ordered[j]}")
        i = j + 1
    return ",".join(out)


def _grid(rows: list[list[Any]]) -> dict[str, Any]:
    cols = max((len(r) for r in rows), default=0)
    cells = [
        {"content": "" if v is None else str(v), "row": r, "col": c}
        for r, row in enumerate(rows)
        for c, v in enumerate(row)
    ]
    return {"rows": len(rows), "cols": cols, "cells": cells}


def _list_nodes(page: int, items: list[Any], out: list[Node]) -> None:
    for item in items:
        if isinstance(item, str):
            out.append(Node(page, {"node_type": "list_item", "text": item}))
        elif isinstance(item, dict):
            if item.get("type") == "list":
                _list_nodes(page, item.get("items") or [], out)
            else:
                text = item.get("value") or item.get("md") or ""
                out.append(Node(page, {"node_type": "list_item", "text": str(text)}))


def items_to_nodes(page: int, items: list[dict[str, Any]]) -> list[Node]:
    """One page of LlamaParse items -> nodes (header/footer/link-only items dropped)."""
    out: list[Node] = []
    for item in items:
        t = item.get("type")
        if t == "heading":
            level = item.get("level")
            out.append(
                Node(
                    page,
                    {
                        "node_type": "heading",
                        "level": int(level) if isinstance(level, int) and 1 <= level <= 6 else 1,
                        "text": str(item.get("value") or ""),
                    },
                )
            )
        elif t == "text":
            out.append(Node(page, {"node_type": "paragraph", "text": str(item.get("value") or "")}))
        elif t == "code":
            out.append(Node(page, {"node_type": "code", "text": str(item.get("value") or "")}))
        elif t == "table":
            rows = item.get("rows")
            if isinstance(rows, list) and rows and all(isinstance(r, list) for r in rows):
                out.append(Node(page, {"node_type": "table", "grid": _grid(rows)}))
            elif item.get("md"):
                out.append(Node(page, {"node_type": "paragraph", "text": str(item["md"])}))
        elif t == "list":
            _list_nodes(page, item.get("items") or [], out)
        elif t == "image" and item.get("caption"):
            out.append(Node(page, {"node_type": "caption", "text": str(item["caption"])}))
    return out


def result_to_nodes(result: dict[str, Any]) -> dict[int, list[Node]]:
    """`?expand=items` response -> {page_number: nodes}. Pages with `success: false` are left
    out (they stay blank)."""
    pages = ((result.get("items") or {}).get("pages")) or []
    out: dict[int, list[Node]] = {}
    for p in pages:
        if not isinstance(p, dict) or p.get("success") is False:
            continue
        number = p.get("page_number")
        if isinstance(number, int) and number >= 1:
            out[number] = items_to_nodes(number, p.get("items") or [])
    return out


class LlamaParseClient:
    def __init__(
        self,
        api_key: str,
        tier: str = "cost_effective",
        base_url: str = BASE_URL,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if tier not in CREDITS_PER_PAGE:
            raise ValueError(f"unknown LlamaParse tier {tier!r}")
        self.tier = tier
        self._sleep, self._clock = sleep, clock
        self._http = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=HTTP_TIMEOUT_S,
            transport=transport,
        )

    @property
    def credits_per_page(self) -> int:
        return CREDITS_PER_PAGE[self.tier]

    def _check(self, response: httpx.Response, what: str) -> dict[str, Any]:
        if response.status_code == 429 or response.status_code >= 500:
            raise LlamaParseError(f"LlamaParse {what}: HTTP {response.status_code}")
        if response.status_code >= 400:
            raise LlamaParseError(
                f"LlamaParse {what}: HTTP {response.status_code}", retryable=False
            )
        body = response.json()
        if not isinstance(body, dict):
            raise LlamaParseError(f"LlamaParse {what}: unexpected response")
        return body

    def parse(self, data: bytes, filename: str, pages: list[int] | None) -> dict[int, list[Node]]:
        """Parse the given 1-based pages (None = all) and return their nodes."""
        config: dict[str, Any] = {"tier": self.tier, "version": "latest"}
        if pages:
            config["page_ranges"] = {"target_pages": page_ranges(pages)}
        try:
            created = self._check(
                self._http.post(
                    "/api/v2/parse/upload",
                    files={"file": (filename, data)},
                    data={"configuration": json.dumps(config)},
                ),
                "upload",
            )
            job_id = created.get("id")
            if not isinstance(job_id, str) or not job_id:
                raise LlamaParseError("LlamaParse upload: no job id")
            deadline = self._clock() + JOB_TIMEOUT_S
            while True:
                job = self._check(self._http.get(f"/api/v2/parse/{job_id}"), "status")
                status = (job.get("job") or {}).get("status")
                if status == "COMPLETED":
                    break
                if status in {"FAILED", "CANCELLED"}:
                    raise LlamaParseError(f"LlamaParse job {status.lower()}", retryable=False)
                if self._clock() > deadline:
                    raise LlamaParseError("LlamaParse job timed out")
                self._sleep(POLL_S)
            result = self._check(
                self._http.get(f"/api/v2/parse/{job_id}", params={"expand": "items"}), "result"
            )
        except httpx.HTTPError as exc:
            raise LlamaParseError(f"LlamaParse unreachable ({type(exc).__name__})") from exc
        return result_to_nodes(result)


MAX_OCR_PAGES_PER_FILE = 100  # D-036
BUDGET_SHARE = 0.8  # stop at 80 % of the monthly credits


def make_ocr_hook(
    client: LlamaParseClient, reserve: Callable[[int, int], bool]
) -> Callable[[bytes, str, list[int] | None, int], OcrOutcome]:
    """Stage 2's OCR hook: caps pages per file, reserves credits (`reserve(credits, pages)`
    returns False when the monthly budget would be passed), then calls LlamaParse. Failures
    mark the pages `error`; only a passing fault (timeout, 5xx, 429) in the whole-file
    fallback raises, so the job is retried."""
    parser = f"llamaparse@{client.tier}"

    def ocr(data: bytes, name: str, pages: list[int] | None, count: int) -> OcrOutcome:
        targets = sorted(set(pages)) if pages is not None else list(range(1, count + 1))
        chosen = targets[:MAX_OCR_PAGES_PER_FILE]
        skipped = {p: "page_cap" for p in targets[MAX_OCR_PAGES_PER_FILE:]}
        if not chosen:
            return OcrOutcome(parser, {}, skipped)
        if not reserve(len(chosen) * client.credits_per_page, len(chosen)):
            return OcrOutcome(parser, {}, {**skipped, **{p: "budget" for p in chosen}})
        try:
            # Always name the pages, so LlamaParse cannot bill more than was reserved.
            nodes = client.parse(data, name, chosen)
        except LlamaParseError as exc:
            # Whole-file fallback: a passing fault is retried (Xberg could not read the file).
            # Blank pages only: keep Xberg's result and mark the pages instead of failing it.
            if exc.retryable and pages is None:
                raise
            return OcrOutcome(parser, {}, {**skipped, **{p: "error" for p in chosen}})
        got = {p: n for p, n in nodes.items() if p in set(chosen)}
        missing = {p: "error" for p in chosen if p not in got}
        return OcrOutcome(parser, got, {**skipped, **missing})

    return ocr
