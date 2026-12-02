"""Phase 5 exit test: hybrid recall@5 ≥ 15/20 on the golden set; a single-file scope never
returns another file; deleted files never appear (plan.md Phase 5, D-040).

Runs the search service behind the MCP tools against dev (Neon, Qdrant, Voyage). The golden set
is over the user's 19 sample files already in dev; this test waits until they are indexed.
Query embeddings are cached in Neon, so only the first run spends Voyage calls.
"""

import os
import time
from typing import Any

import pytest

from evals.run import Question, evaluate, is_correct, load_golden, report, resolve
from shared.catalog import DEFAULT_WORKSPACE, Catalog
from shared.config import Settings
from shared.locator import Locator
from shared.models import Scope
from shared.parsed import ParsedReader
from shared.search import SearchService

pytestmark = pytest.mark.exit

SETTINGS = Settings()
needs_all = pytest.mark.skipif(
    not (
        SETTINGS.database_url is not None
        and SETTINGS.qdrant_url
        and SETTINGS.qdrant_api_key is not None
        and SETTINGS.voyage_api_key is not None
    ),
    reason="DATABASE_URL, QDRANT_URL, QDRANT_API_KEY and VOYAGE_API_KEY are required",
)
INDEX_TIMEOUT_S = 900  # first deploy: chunk + embed the samples under Voyage's rate limit
RECALL_NEEDED = 15


@pytest.fixture(scope="module")
def golden() -> dict[str, Any]:
    from api.search_tools import make_search_factory

    url = SETTINGS.database_url.get_secret_value() if SETTINGS.database_url else ""
    catalog = Catalog(url, DEFAULT_WORKSPACE)
    questions = load_golden()
    paths = sorted({q.file for q in questions})
    deadline = time.monotonic() + INDEX_TIMEOUT_S
    status: dict[str, str] = {}
    while time.monotonic() < deadline:
        found = catalog.list_files(Scope(paths=["/*"]), "path", 200, None, 20000).items
        status = {f.path: f.status for f in found if f.path in paths}
        if len(status) == len(paths) and all(s == "indexed" for s in status.values()):
            break
        time.sleep(15)
    not_ready = {p: status.get(p, "missing") for p in paths if status.get(p) != "indexed"}
    assert not not_ready, f"golden files not indexed after {INDEX_TIMEOUT_S}s: {not_ready}"
    resolve(questions, url)
    unresolved = [q.id for q in questions if not q.answers]
    assert not unresolved, f"golden answers not found in parsed text: {unresolved}"
    # Wait for Voyage's rate limit instead of falling back to BM25-only results.
    service = make_search_factory(SETTINGS, query_wait_s=120)(DEFAULT_WORKSPACE)
    reader = ParsedReader(url, DEFAULT_WORKSPACE)
    return {"service": service, "questions": questions, "catalog": catalog, "reader": reader}


@needs_all
def test_hybrid_recall_at_5(golden: dict[str, Any]) -> None:
    service: SearchService = golden["service"]
    questions: list[Question] = golden["questions"]
    results = evaluate(service, questions, ["hybrid", "sparse"], k=5)
    print(report(results, questions))
    hybrid = results[0]
    assert not hybrid.fallbacks, f"dense search fell back to BM25 for {hybrid.fallbacks}"
    assert hybrid.recall >= RECALL_NEEDED, report(results, questions)


@needs_all
def test_single_file_scope_never_leaks(golden: dict[str, Any]) -> None:
    service: SearchService = golden["service"]
    questions: list[Question] = golden["questions"]
    doc_ids = sorted({q.doc_id for q in questions if q.doc_id})
    for i, q in enumerate(questions):
        other = next(d for d in doc_ids[i % len(doc_ids) :] + doc_ids if d != q.doc_id)
        scope = Scope(doc_ids=[other])
        for mode in ("hybrid", "sparse"):
            hits = service.semantic(q.question, mode=mode, scope=scope, top_k=10).hits  # type: ignore[arg-type]
            assert all(h.doc_id == other for h in hits), (q.id, mode, [h.doc_id for h in hits])
        own = service.semantic(q.question, scope=Scope(doc_ids=[q.doc_id or ""]), top_k=5).hits
        assert all(h.doc_id == q.doc_id for h in own), q.id
    typed = service.semantic("supplier lead time", scope=Scope(types=["xlsx"]), top_k=10).hits
    assert typed and all(h.type == "xlsx" for h in typed)


@needs_all
def test_hit_locator_reads_the_whole_passage(golden: dict[str, Any]) -> None:
    """#18 / D-044: `read` on a hit's locator returns every block the hit covers."""
    service: SearchService = golden["service"]
    reader: ParsedReader = golden["reader"]
    runs = 0
    for q in golden["questions"][:8]:
        for h in service.semantic(q.question, mode="sparse", top_k=10).hits:
            assert h.blocks, h.locator
            first, last = h.blocks
            out = reader.read(Locator.parse(h.locator), "block", 0, 20000)
            got = [Locator.parse(b.locator).block_no for b in out.blocks]
            assert got == list(range(first, last + 1)), (h.locator, got)
            runs += last > first
    assert runs, "no multi-block hit seen; the check proved nothing"


@needs_all
def test_file_level_search_is_selective_and_shows_passages(golden: dict[str, Any]) -> None:
    """#19 / D-045: file hits carry their best passage; an unrelated query hides weak files."""
    service: SearchService = golden["service"]
    reader: ParsedReader = golden["reader"]
    q = golden["questions"][0]
    hits = service.semantic(q.question, level="file", top_k=20).hits
    own = next((h for h in hits if h.doc_id == q.doc_id), None)
    assert own is not None and own.passage, [h.path for h in hits]
    assert reader.read(Locator.parse(own.passage), "block", 0, 20000).blocks
    every = service.semantic("giraffe migration in the Serengeti", level="file", min_score=0)
    some = service.semantic("giraffe migration in the Serengeti", level="file")
    assert len(some.hits) < len(every.hits), (len(some.hits), len(every.hits))


@needs_all
def test_keyword_modes_find_exact_ids(golden: dict[str, Any]) -> None:
    service: SearchService = golden["service"]
    q15 = next(q for q in golden["questions"] if q.id == "q15")
    exact = service.keyword("NWF/2026/10/0871", mode="exact").hits
    assert any(is_correct(q15, h) for h in exact), [h.locator for h in exact]
    phrase = service.keyword("battery leasing", mode="phrase").hits
    assert phrase and all("battery leasing" in h.snippet.lower() for h in phrase)
    regex = service.keyword(r"NWF/\d{4}/\d{2}/\d{4}", mode="regex").hits
    assert any(h.doc_id == q15.doc_id for h in regex)


@needs_all
def test_deleted_files_never_appear(golden: dict[str, Any]) -> None:
    """Earlier exit runs soft-delete their files (Phase 4 deck: 'Fleet Electrification'); their
    points may still be in Qdrant, but no hit may be a deleted file."""
    service: SearchService = golden["service"]
    catalog: Catalog = golden["catalog"]
    for mode in ("sparse", "hybrid"):
        hits = service.semantic("Fleet Electrification battery leasing", mode=mode, top_k=50).hits  # type: ignore[arg-type]
        for h in hits:
            detail = catalog.get_file(h.doc_id)
            assert detail is not None and not detail.file.deleted, h.path
    assert os.getenv("APP_ENV", "dev") == "dev"
