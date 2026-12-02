"""Phase 4 exit test: an agent opens a deck outline, reads slide 7, expands to its section and
quotes exact text with its locator (plan.md); plus a text PDF read exactly and a scanned page
read through the LlamaParse fallback.

Like Phase 3 (D-031), CI drives the real services one layer below HTTP auth: the upload
service (Neon dev + B2), the deployed worker (woken with the internal token, so stage 2 runs on
Render with Xberg and live LlamaParse) and the reader behind MCP `get_file` / `read`. The same
steps through MCP by a signed-in agent are recorded in docs/phases/phase-4.md.

Each run uses its own folder `/_exit/phase4/<run>/` with unique bytes, soft-deleted at the end.
LlamaParse cost: one scanned page per run (3 credits at `cost_effective`).
"""

import os
import re
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from shared.blobstore import BlobStore
from shared.catalog import DEFAULT_WORKSPACE, Catalog
from shared.config import Settings
from shared.locator import Locator
from shared.parsed import ParsedReader
from shared.uploads import PostgresUploadDB, UploadService
from tests.samples import DECK_SECTIONS, deck_slides, deck_with_sections, scanned_pdf, text_pdf

pytestmark = pytest.mark.exit

WORKER_BASE_URL = os.getenv("WORKER_BASE_URL", "").rstrip("/")
INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN", "")
SETTINGS = Settings()
needs_all = pytest.mark.skipif(
    not (
        SETTINGS.database_url is not None
        and SETTINGS.b2_application_key is not None
        and WORKER_BASE_URL
        and INTERNAL_API_TOKEN
    ),
    reason="DATABASE_URL, B2_*, WORKER_BASE_URL and INTERNAL_API_TOKEN are required",
)

# From Phase 5 files move on to `chunked` / `indexed` (D-041); parsing is done at any of these.
PARSED_OR_LATER = {"parsed", "tagged", "chunked", "indexed"}
PARSE_TIMEOUT_S = 420  # cold start of the free worker + Xberg + a LlamaParse job


@pytest.fixture(scope="module")
def run() -> Iterator[dict[str, Any]]:
    marker = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    reference = f"{uuid.uuid4().int % 10**6:06d}"
    url = SETTINGS.database_url.get_secret_value() if SETTINGS.database_url else ""
    state: dict[str, Any] = {
        "marker": marker,
        "reference": reference,
        "folder": f"/_exit/phase4/{marker}",
        "service": UploadService(
            PostgresUploadDB(url),
            BlobStore(SETTINGS),
            env=SETTINGS.app_env,
            workspace="default",
            max_bytes=SETTINGS.upload_max_bytes,
        ),
        "catalog": Catalog(url, DEFAULT_WORKSPACE),
        "reader": ParsedReader(url, DEFAULT_WORKSPACE),
        "docs": {},
    }
    yield state
    for doc_id in state["docs"].values():
        try:
            state["catalog"].set_deleted(doc_id, "exit-test", True)
        except Exception as exc:  # cleanup must not hide the real failure
            print(f"cleanup failed for {doc_id}: {type(exc).__name__}")


PDF_SENTENCE = "Cloud costs grew 18% to INR 4.2 Cr, including the Azure EA true-up."


@needs_all
def test_files_are_parsed_on_render(run: dict[str, Any]) -> None:
    marker, folder = run["marker"], run["folder"]
    files = {
        "deck": (f"{folder}/Q3_Review.pptx", deck_with_sections(marker)),
        "pdf": (f"{folder}/finance.pdf", text_pdf(PDF_SENTENCE, marker)),
        "scan": (
            f"{folder}/scanned_delivery_note.pdf",
            scanned_pdf(["SCANNED DELIVERY NOTE", f"Reference DN {run['reference']}"]),
        ),
    }
    for key, (path, data) in files.items():
        result = run["service"].upload_bytes(path, data, None, "exit-test")
        assert result.outcome == "confirmed", (key, result.outcome)
        run["docs"][key] = result.doc_id

    wake = httpx.post(
        f"{WORKER_BASE_URL}/internal/jobs/wake",
        headers={"Authorization": f"Bearer {INTERNAL_API_TOKEN}"},
        timeout=150,
    )
    assert wake.status_code == 202, wake.text[:200]

    pending = dict(run["docs"])
    deadline = time.monotonic() + PARSE_TIMEOUT_S
    statuses: dict[str, Any] = {}
    while pending and time.monotonic() < deadline:
        for key, doc_id in list(pending.items()):
            detail = run["catalog"].get_file(doc_id)
            assert detail is not None
            statuses[key] = (detail.file.status, detail.versions[0].error)
            if detail.file.status in PARSED_OR_LATER | {"failed"}:
                del pending[key]
        if pending:
            time.sleep(5)
    assert not pending, f"not parsed after {PARSE_TIMEOUT_S}s: {statuses}"
    assert all(s in PARSED_OR_LATER for s, _ in statuses.values()), statuses


def _require_parsed(run: dict[str, Any]) -> None:
    if len(run["docs"]) < 3:
        pytest.fail("the parse test did not finish")


@needs_all
def test_agent_reads_slide_7_and_its_section(run: dict[str, Any]) -> None:
    _require_parsed(run)
    reader: ParsedReader = run["reader"]
    doc_id = run["docs"]["deck"]
    slides = deck_slides(run["marker"])

    # 1. Outline: ten slides with titles and locators.
    outline = reader.outline(doc_id, None, 4000)
    assert outline is not None and not outline.truncated
    assert [u.unit for u in outline.units] == [f"slide:{n}" for n in range(1, 11)]
    assert [u.title for u in outline.units] == [s["title"] for s in slides]
    seven = outline.units[6]
    assert seven.locator == f"{doc_id}@1/slide:7" and seven.meta["section"] == "Electrification"

    # 2. Read slide 7: title, bullets and speaker notes, exactly, each with its locator.
    unit = reader.read(Locator.parse(seven.locator), "unit", 0, 2000)
    spec = slides[6]
    assert [(b.kind, b.text) for b in unit.blocks] == [
        ("heading", spec["title"]),
        ("paragraph", spec["bullets"][0]),
        ("paragraph", spec["bullets"][1]),
        ("notes", spec["notes"]),
    ]
    assert [b.locator for b in unit.blocks] == [f"{doc_id}@1/slide:7/b:{n}" for n in (1, 2, 3, 4)]

    # 3. Expand from one bullet to its section: the PowerPoint section "Electrification".
    section = reader.read(Locator.parse(f"{doc_id}@1/slide:7/b:2"), "section", 0, 5000)
    assert not section.truncated
    units = sorted({Locator.parse(b.locator).unit for b in section.blocks}, key=lambda u: u or "")
    assert units == [f"slide:{n}" for n in DECK_SECTIONS["Electrification"]]
    assert spec["notes"] in [b.text for b in section.blocks]

    # 4. Quote: a block's locator reads back the same exact text; a span is exact too.
    quote = unit.blocks[1]
    again = reader.read(Locator.parse(quote.locator), "block", 0, 500)
    assert [b.text for b in again.blocks] == [quote.text]
    span = reader.read(Locator.parse(f"{quote.locator}#0-7"), "block", 0, 500)
    assert span.blocks[0].text == quote.text[:7]
    assert span.blocks[0].locator == f"{quote.locator}#0-7"


@needs_all
def test_text_pdf_is_read_exactly(run: dict[str, Any]) -> None:
    _require_parsed(run)
    doc_id = run["docs"]["pdf"]
    page = run["reader"].read(Locator.parse(f"{doc_id}@1/page:1"), "unit", 0, 2000)
    text = " ".join(b.text for b in page.blocks)
    assert PDF_SENTENCE in text, text[:300]


@needs_all
def test_scanned_page_is_read_through_llamaparse(run: dict[str, Any]) -> None:
    _require_parsed(run)
    doc_id = run["docs"]["scan"]
    outline = run["reader"].outline(doc_id, None, 2000)
    assert outline is not None and outline.units[0].meta.get("is_blank") is None, outline
    page = run["reader"].read(Locator.parse(f"{doc_id}@1/page:1"), "unit", 0, 2000)
    text = re.sub(r"\s+", " ", " ".join(b.text for b in page.blocks)).upper()
    assert "DELIVERY NOTE" in text and run["reference"] in text, text[:300]
