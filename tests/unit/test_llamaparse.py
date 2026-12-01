"""LlamaParse fallback (no network): client against a mock transport, OCR hook caps and
budget, merging OCR pages into the Xberg result, and the reprocess endpoint's guard."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.samples import blank_pdf
from workers.llamaparse import (
    LlamaParseClient,
    LlamaParseError,
    items_to_nodes,
    make_ocr_hook,
    page_ranges,
    result_to_nodes,
)
from workers.stage2 import Node, OcrOutcome, PageInfo, build_document, merge_ocr, parse_file

DOC = "d_0941c5fc9471f98a"

RESULT = {
    "job": {"id": "j1", "status": "COMPLETED"},
    "items": {
        "pages": [
            {
                "page_number": 1,
                "success": True,
                "items": [
                    {"type": "heading", "level": 1, "value": "INVOICE NWF-0871"},
                    {"type": "text", "value": "Bill to: Northwind Freight"},
                    {"type": "table", "rows": [["Item", "Amount"], ["Fuel", "1,200"]]},
                    {"type": "list", "items": [{"type": "text", "value": "Net 30"}, "Pay by UPI"]},
                    {"type": "footer", "items": []},
                    {"type": "image", "url": "x", "caption": "Company stamp"},
                ],
            },
            {"page_number": 2, "success": False, "error": "unreadable"},
        ]
    },
}


def test_page_ranges() -> None:
    assert page_ranges([7, 1, 2, 3, 3, 9, 10]) == "1-3,7,9-10"
    assert page_ranges([4]) == "4"


def test_items_to_nodes_and_failed_pages() -> None:
    by_page = result_to_nodes(RESULT)
    assert list(by_page) == [1]  # page 2 failed: left out
    kinds = [n.content["node_type"] for n in by_page[1]]
    assert kinds == ["heading", "paragraph", "table", "list_item", "list_item", "caption"]
    assert (
        items_to_nodes(3, [{"type": "heading", "level": 99, "value": "x"}])[0].content["level"] == 1
    )


def _client(handler: Any, clock: list[float] | None = None) -> LlamaParseClient:
    ticks = clock if clock is not None else [0.0]
    return LlamaParseClient(
        "k",
        "cost_effective",
        transport=httpx.MockTransport(handler),
        sleep=lambda s: ticks.__setitem__(0, ticks[0] + s),
        clock=lambda: ticks[0],
    )


def test_client_uploads_polls_and_reads_items() -> None:
    seen: list[tuple[str, str]] = []
    polls = iter(["PENDING", "RUNNING", "COMPLETED"])

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer k"
        if request.method == "POST":
            body = request.content.decode("latin-1")
            assert 'name="configuration"' in body and '"target_pages": "1,3"' in body
            assert '"tier": "cost_effective"' in body
            return httpx.Response(200, json={"id": "j1", "status": "PENDING"})
        if request.url.params.get("expand") == "items":
            return httpx.Response(200, json=RESULT)
        return httpx.Response(200, json={"job": {"id": "j1", "status": next(polls)}})

    nodes = _client(handler).parse(b"%PDF", "scan.pdf", [3, 1])
    assert nodes[1][0].content == {"node_type": "heading", "level": 1, "text": "INVOICE NWF-0871"}
    assert seen[0] == ("POST", "/api/v2/parse/upload")
    assert seen.count(("GET", "/api/v2/parse/j1")) == 4  # 3 polls + the result


@pytest.mark.parametrize(
    ("status", "job_status", "retryable"),
    [(400, None, False), (429, None, True), (503, None, True), (200, "FAILED", False)],
)
def test_client_errors(status: int, job_status: str | None, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            if job_status is None:
                return httpx.Response(status, json={"detail": "x"})
            return httpx.Response(200, json={"id": "j1"})
        return httpx.Response(200, json={"job": {"status": job_status}})

    with pytest.raises(LlamaParseError) as err:
        _client(handler).parse(b"x", "a.pdf", None)
    assert err.value.retryable is retryable


def test_client_times_out() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"id": "j1"})
        return httpx.Response(200, json={"job": {"status": "RUNNING"}})

    with pytest.raises(LlamaParseError, match="timed out") as err:
        _client(handler).parse(b"x", "a.pdf", None)
    assert err.value.retryable


class FakeClient:
    tier = "cost_effective"
    credits_per_page = 3

    def __init__(self, fail: LlamaParseError | None = None) -> None:
        self.calls: list[list[int] | None] = []
        self.fail = fail

    def parse(self, data: bytes, name: str, pages: list[int] | None) -> dict[int, list[Node]]:
        self.calls.append(pages)
        if self.fail:
            raise self.fail
        wanted = pages or [1, 2]
        return {p: [Node(p, {"node_type": "paragraph", "text": f"ocr {p}"})] for p in wanted}


def test_hook_caps_pages_and_reserves_credits() -> None:
    client, reserved = FakeClient(), []
    hook = make_ocr_hook(client, lambda c, p: reserved.append((c, p)) or True)  # type: ignore[arg-type,func-returns-value]
    out = hook(b"x", "a.pdf", list(range(1, 106)), 105)
    assert client.calls == [list(range(1, 101))] and reserved == [(300, 100)]
    assert set(out.nodes) == set(range(1, 101))
    assert out.skipped == {p: "page_cap" for p in range(101, 106)}
    assert out.parser == "llamaparse@cost_effective"


def test_hook_budget_and_errors() -> None:
    client = FakeClient()
    out = make_ocr_hook(client, lambda c, p: False)(b"x", "a.pdf", [2], 3)  # type: ignore[arg-type]
    assert client.calls == [] and out.skipped == {2: "budget"}

    broken = FakeClient(LlamaParseError("down"))
    out = make_ocr_hook(broken, lambda c, p: True)(b"x", "a.pdf", [2], 3)  # type: ignore[arg-type]
    assert out.nodes == {} and out.skipped == {2: "error"}
    with pytest.raises(LlamaParseError):  # whole-file fallback: retried by the job
        make_ocr_hook(broken, lambda c, p: True)(b"x", "a.pdf", None, 2)  # type: ignore[arg-type]
    rejected = FakeClient(LlamaParseError("bad file", retryable=False))
    out = make_ocr_hook(rejected, lambda c, p: True)(b"x", "a.pdf", None, 2)  # type: ignore[arg-type]
    assert out.skipped == {1: "error", 2: "error"}


def test_merge_ocr_marks_pages_and_keeps_order() -> None:
    nodes = [
        Node(1, {"node_type": "heading", "level": 1, "text": "Report"}),
        Node(None, {"node_type": "paragraph", "text": "p1"}),
        Node(3, {"node_type": "paragraph", "text": "p3"}),
    ]
    pages = [PageInfo(1), PageInfo(2, is_blank=True), PageInfo(3), PageInfo(4, is_blank=True)]
    outcome = OcrOutcome(
        "llamaparse@cost_effective",
        {2: [Node(2, {"node_type": "paragraph", "text": "scanned"})]},
        {4: "budget"},
    )
    merged, infos = merge_ocr(nodes, pages, outcome)
    doc = build_document(DOC, 1, "h", "page", merged, infos)
    p1, p2, p3, p4 = doc.units
    assert [b.text for b in p1.blocks] == ["Report", "p1"]
    assert [b.text for b in p2.blocks] == ["scanned"] and p2.ocr
    assert p2.parser == "llamaparse@cost_effective" and p2.meta == {}
    assert p2.blocks[0].section_label == "Report"  # headings carry across OCR pages
    assert p3.parser.startswith("xberg") and not p3.ocr
    assert p4.meta == {"is_blank": True, "ocr_skipped": "budget"} and p4.blocks == []
    assert [b.seq for u in doc.units for b in u.blocks] == [1, 2, 3, 4]


def test_parse_file_sends_blank_pdf_pages_to_ocr(tmp_path: Path) -> None:
    pytest.importorskip("xberg")
    path = tmp_path / "scan.pdf"
    path.write_bytes(blank_pdf(2))
    asked: list[Any] = []

    def ocr(data: bytes, name: str, pages: list[int] | None, count: int) -> OcrOutcome:
        asked.append((name, pages, count))
        return OcrOutcome(
            "llamaparse@fast",
            {p: [Node(p, {"node_type": "paragraph", "text": f"text {p}"})] for p in pages or []},
        )

    doc = parse_file(path, "scan.pdf", "pdf", DOC, 1, "h", ocr=ocr, page_count=2)
    assert asked == [("scan.pdf", [1, 2], 2)]
    assert [(u.unit_id, [b.text for b in u.blocks], u.ocr) for u in doc.units] == [
        ("page:1", ["text 1"], True),
        ("page:2", ["text 2"], True),
    ]
    body = json.loads(__import__("gzip").decompress(doc.to_json_gz()))
    assert body["units"][0]["parser"] == "llamaparse@fast"


def test_reprocess_endpoint_needs_internal_token() -> None:
    from fastapi.testclient import TestClient

    from api.main import create_app
    from shared.config import Settings

    app = create_app(Settings(internal_api_token="t" * 32))  # type: ignore[arg-type]
    client = TestClient(app)
    assert client.post("/internal/reprocess", json={"doc_id": DOC}).status_code == 401
    ok = client.post(
        "/internal/reprocess",
        json={"doc_id": DOC},
        headers={"Authorization": "Bearer " + "t" * 32},
    )
    assert ok.status_code == 503  # no catalog configured in tests


def test_reprocess_request_is_validated() -> None:
    from pydantic import ValidationError

    from shared.reprocess import ReprocessRequest

    assert ReprocessRequest(doc_id=DOC).from_stage == "parse"
    for bad in (
        {"doc_id": "../x"},
        {"doc_id": DOC, "version": 2**31},
        {"doc_id": DOC, "version": 0},
    ):
        with pytest.raises(ValidationError):
            ReprocessRequest(**bad)  # type: ignore[arg-type]


def test_runner_skips_a_job_whose_version_moved_on() -> None:
    from workers.jobs import Job, Runner, VersionToProcess

    closed: list[Any] = []

    class Queue:
        def __init__(self) -> None:
            self.jobs = [Job(1, DOC, 1, "parse", 1, 3)]

        def claim(self) -> Job | None:
            return self.jobs.pop() if self.jobs else None

        def version(self, job: Job) -> VersionToProcess:
            return VersionToProcess(DOC, 1, "a.pdf", "0" * 64, 1, "dev/raw/x/v1/a.pdf", "uploaded")

        def finish_parse(self, job: Job, parsed: Any) -> None:
            closed.append(parsed)

    def download(_key: str, _dest: Path) -> None:
        raise AssertionError("a skipped job must not download")

    Runner(Queue(), download, list, lambda *_: None).run()  # type: ignore[arg-type]
    assert closed == [None]
