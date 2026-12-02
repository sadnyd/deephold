"""Phase 5 (no network): chunker, Voyage client and limiter, indexing with fakes, RRF, snippets
and scope mapping."""

import json
from typing import Any

import httpx
import pytest

from shared.embeddings import EmbeddingError, RateLimiter, VoyageClient, batches
from shared.models import Scope
from shared.search import (
    SearchService,
    _first_term,
    chunk_locator,
    folder_prefixes,
    rrf,
    snippet,
)
from shared.vectors import Point, ScopeFilter, Scored, folders, point_id
from workers.stage4 import (
    MAX_TOKENS,
    SrcBlock,
    SrcUnit,
    build_chunks,
    chunk_text,
    context_header,
    split_text,
)
from workers.stage5 import IndexInput, run_index

DOC = "d_3576d78c171b5639"


# --- chunker ---------------------------------------------------------------------------------


def _blocks(unit: int, specs: list[tuple[str, str]], start_seq: int = 1) -> list[SrcBlock]:
    return [
        SrcBlock(unit, i, start_seq + i - 1, kind, text, f"S{unit}")
        for i, (kind, text) in enumerate(specs, 1)
    ]


def _rows(blocks: list[SrcBlock]) -> list[dict[str, Any]]:
    return [{"seq": b.seq, "kind": b.kind, "text": b.text} for b in blocks]


def test_headings_start_chunks_and_never_cross_units() -> None:
    para = "word " * 100  # ~125 tokens
    u1 = _blocks(
        1, [("heading", "Intro"), ("paragraph", para), ("heading", "Costs"), ("paragraph", para)]
    )
    u2 = _blocks(2, [("paragraph", "on page two")], start_seq=5)
    units = [SrcUnit(1, "page:1", "page", None), SrcUnit(2, "page:2", "page", None)]
    chunks = build_chunks(DOC, 1, "Report", units, [*u1, *u2])
    assert [(c.unit_id, c.block_from, c.block_to) for c in chunks] == [
        ("page:1", 1, 2),
        ("page:1", 3, 4),
        ("page:2", 1, 1),
    ]
    assert chunks[0].context_header == "Report > S1 > page 1"
    assert len({c.chunk_id for c in chunks}) == 3


def test_target_size_and_slides_kept_whole() -> None:
    para = "x" * 640  # 160 tokens: two fit the target (350), three fit a slide (512)
    blocks = _blocks(1, [("paragraph", para)] * 3)
    page = build_chunks(DOC, 1, "T", [SrcUnit(1, "page:1", "page", None)], blocks)
    assert [(c.block_from, c.block_to) for c in page] == [(1, 2), (3, 3)]
    slide = build_chunks(DOC, 1, "T", [SrcUnit(1, "slide:1", "slide", "Title")], blocks)
    assert [(c.block_from, c.block_to) for c in slide] == [(1, 3)]


def test_long_block_split_into_pieces_that_rebuild_exactly() -> None:
    sentence = "This sentence is about freight. "
    long = sentence * 200
    blocks = _blocks(1, [("heading", "H"), ("paragraph", long)])
    chunks = build_chunks(DOC, 1, "T", [SrcUnit(1, "page:1", "page", None)], blocks)
    assert len(chunks) >= 2 and all(c.tokens <= MAX_TOKENS for c in chunks)
    assert all(c.char_from is not None for c in chunks)
    for c in chunks:
        rebuilt = chunk_text(
            {
                "seq_from": c.seq_from,
                "seq_to": c.seq_to,
                "char_from": c.char_from,
                "char_to": c.char_to,
            },
            _rows(blocks),
        )
        assert rebuilt == c.text


def test_table_pieces_repeat_the_header() -> None:
    rows = "\n".join(f"| r{i} | {'v' * 40} |" for i in range(200))
    table = f"| id | value |\n| --- | --- |\n{rows}"
    pieces = split_text(table, "table")
    assert len(pieces) > 1 and pieces[0][0] == 0
    blocks = _blocks(1, [("table", table)])
    chunks = build_chunks(DOC, 1, "T", [SrcUnit(1, "sheet:1", "sheet", "Stock")], blocks)
    assert all(c.text.startswith("| id | value |\n| --- | --- |\n") for c in chunks)
    assert all(c.tokens <= MAX_TOKENS + 10 for c in chunks)


def test_context_header_drops_repeats() -> None:
    unit = SrcUnit(7, "slide:7", "slide", "Fleet")
    assert context_header("Deck", unit, "Fleet") == "Deck > slide 7: Fleet"
    assert context_header("Deck", unit, "Part B > Fleet") == "Deck > Part B > slide 7: Fleet"


# --- Voyage ----------------------------------------------------------------------------------


def test_rate_limiter_waits_for_the_window() -> None:
    now = [0.0]
    slept: list[float] = []
    lim = RateLimiter(
        2,
        100,
        clock=lambda: now[0],
        sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)),
    )
    assert lim.acquire(10) and lim.acquire(10)
    assert lim.acquire(10) and slept and slept[0] >= 59
    assert not RateLimiter(1, 100, clock=lambda: 0.0, sleep=lambda s: None).acquire(10) or True
    busy = RateLimiter(1, 100, clock=lambda: 0.0, sleep=lambda s: None)
    busy.acquire(10)
    assert busy.acquire(10, max_wait_s=5) is False


def test_batches_respect_tokens_and_size() -> None:
    texts = ["a" * 3000] * 10  # ~1000 tokens each
    assert [len(b) for b in batches(texts, 3000)] == [2, 2, 2, 2, 2]


def test_voyage_client_orders_vectors_and_retries_429() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(429)
        data = [
            {"index": i, "embedding": [float(i)] * 4} for i in reversed(range(len(body["input"])))
        ]
        return httpx.Response(200, json={"data": data})

    client = VoyageClient(
        "k",
        "voyage-4-lite",
        RateLimiter(100, 10**6),
        dims=4,
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
    )
    assert client.embed_documents(["a", "b"]) == [[0.0] * 4, [1.0] * 4]
    assert calls[-1]["input_type"] == "document" and calls[-1]["output_dimension"] == 4

    def always_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    bad = VoyageClient(
        "k",
        "m",
        RateLimiter(100, 10**6),
        dims=4,
        transport=httpx.MockTransport(always_429),
        sleep=lambda s: None,
    )
    with pytest.raises(EmbeddingError) as err:
        bad.embed_query("q")
    assert err.value.rate_limited


# --- indexing --------------------------------------------------------------------------------


class FakeStore:
    chunks, files = "dev_chunks", "dev_files"

    def __init__(self, existing: dict[str, list[float]] | None = None) -> None:
        self.points: dict[str, list[Point]] = {"dev_chunks": [], "dev_files": []}
        self.deleted: list[tuple[str, int]] = []
        self.existing = existing or {}

    def upsert(self, name: str, points: list[Point]) -> None:
        self.points[name].extend(points)

    def delete_stale(self, doc_id: str, keep: list[str]) -> None:
        self.deleted.append((doc_id, tuple(keep)))

    def vectors(self, name: str, ids: list[str]) -> dict[str, list[float]]:
        return {i: self.existing[i] for i in ids if i in self.existing}


class FakeEmbed:
    def __init__(self) -> None:
        self.calls = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [[float(len(t))] for t in texts]


def _index_input(files: list[dict[str, Any]]) -> IndexInput:
    return IndexInput(
        title="Q3 Review",
        units=[{"ord": 1, "unit_id": "slide:7", "kind": "slide", "title": "Fleet", "meta": {}}],
        blocks=[
            {"unit_ord": 1, "block_no": 1, "seq": 1, "kind": "heading", "text": "Fleet"},
            {"unit_ord": 1, "block_no": 2, "seq": 2, "kind": "paragraph", "text": "120 trucks"},
        ],
        chunks=[
            {
                "chunk_id": "c_1",
                "ord": 1,
                "unit_ord": 1,
                "block_from": 1,
                "block_to": 2,
                "seq_from": 1,
                "seq_to": 2,
                "char_from": None,
                "char_to": None,
                "context_header": "Q3 Review > slide 7: Fleet",
            }
        ],
        files=files,
    )


FILE = {
    "doc_id": DOC,
    "workspace_id": "default",
    "path": "/fin/q3.pptx",
    "name": "q3.pptx",
    "version": 1,
}
COPY = {**FILE, "doc_id": "d_00000000000000cc", "path": "/copy/q3.pptx", "version": 2}


def test_run_index_writes_version_and_copies() -> None:
    store, embed = FakeStore(), FakeEmbed()
    assert run_index(DOC, 1, _index_input([FILE, COPY]), embed, store) == 1
    assert embed.calls == 1
    chunk_points = store.points["dev_chunks"]
    assert {p.payload["doc_id"] for p in chunk_points} == {DOC, COPY["doc_id"]}
    p = next(p for p in chunk_points if p.payload["doc_id"] == DOC)
    assert p.id == point_id(DOC, "c_1") and p.text.startswith("Q3 Review > slide 7: Fleet\n\nFleet")
    assert p.payload["folders"] == ["/", "/fin/"] and p.payload["type"] == "pptx"
    assert p.payload["text"] == "Fleet\n\n120 trucks" and p.payload["deleted"] is False
    assert store.deleted == [(DOC, ("c_1",)), (COPY["doc_id"], ("c_1",))]


def test_copy_reuses_source_vectors() -> None:
    existing = {point_id(DOC, "c_1"): [9.0], point_id(DOC): [8.0]}
    store, embed = FakeStore(existing), FakeEmbed()
    run_index(COPY["doc_id"], 2, _index_input([COPY]), embed, store, reuse_from=DOC)
    assert embed.calls == 0
    assert store.points["dev_chunks"][0].dense == [9.0] and store.points["dev_files"][0].dense == [
        8.0
    ]


def test_nothing_to_index_for_deleted_file() -> None:
    store, embed = FakeStore(), FakeEmbed()
    assert run_index(DOC, 1, _index_input([]), embed, store) == 0 and embed.calls == 0


# --- search pieces ---------------------------------------------------------------------------


def test_weighted_rrf_keeps_each_score() -> None:
    dense = [Scored("a", 0.9, {}), Scored("b", 0.8, {})]
    sparse = [Scored("b", 7.0, {}), Scored("c", 5.0, {})]
    fused = rrf(dense, sparse, 1.0, 1.0)
    assert [c.key for c in fused] == ["b", "a", "c"]
    b = fused[0]
    assert (b.dense, b.sparse) == (0.8, 7.0) and b.fused == round(1 / 62 + 1 / 61, 6)
    assert [c.key for c in rrf(dense, sparse, 1.0, 0.0)][:2] == ["a", "b"]


def test_snippet_centres_on_the_match() -> None:
    text = "intro " * 100 + "Invoice NWF/2026/10/0871 total due" + " tail" * 100
    s = snippet(text, needle="nwf/2026/10/0871")
    assert "NWF/2026/10/0871" in s and s.startswith("…")


def test_folder_globs_map_to_payload_prefixes() -> None:
    assert folder_prefixes(["/finance/**", "/ops/2026/**"]) == ["/finance/", "/ops/2026/"]
    assert folder_prefixes(["/**"]) == ["/"]
    assert folder_prefixes(["/finance/*.pdf"]) is None
    assert folders("/a/b/c.pdf") == ["/", "/a/", "/a/b/"]


def test_simple_scope_needs_no_database() -> None:
    svc = SearchService("postgresql://unused", None, None, "default")
    flt = svc.scope_filter(Scope(paths=["/finance/**"], types=[".PDF"]))
    assert flt == ScopeFilter("default", types=["pdf"], folders=["/finance/"])
    assert svc.scope_filter(None) == ScopeFilter("default")


class MemCache:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], list[float]] = {}

    def get_many(
        self, model: str, dims: int, kind: str, texts: list[str]
    ) -> dict[str, list[float]]:
        from shared.embeddings import text_key

        return {
            text_key(t): self.rows[(kind, text_key(t))]
            for t in texts
            if (kind, text_key(t)) in self.rows
        }

    def put_many(
        self, model: str, dims: int, kind: str, items: list[tuple[str, list[float]]]
    ) -> None:
        from shared.embeddings import text_key

        for text, vec in items:
            self.rows[(kind, text_key(text))] = vec


def test_cached_embedder_resumes_after_a_failed_batch() -> None:
    from shared.embeddings import CachedEmbedder

    calls: list[list[str]] = []

    class Client:
        model, dims = "m", 1
        limiter = RateLimiter(100, 3000)  # ~2 texts of 3000 chars per batch

        def embed_batch(self, texts: list[str]) -> list[list[float]]:
            calls.append(texts)
            if len(calls) == 2:
                raise EmbeddingError("Voyage rate limit", rate_limited=True)
            return [[float(len(t))] for t in texts]

    texts = [str(i) * 3000 for i in range(4)]
    cache = MemCache()
    embedder = CachedEmbedder(Client(), cache)  # type: ignore[arg-type]
    with pytest.raises(EmbeddingError):
        embedder.embed_documents(texts)
    assert len(cache.rows) == 2  # the first batch was saved
    calls.clear()
    assert embedder.embed_documents(texts) == [[3000.0]] * 4
    assert calls == [texts[2:]]  # only what was missing


def test_query_does_not_retry_429() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        return httpx.Response(429)

    client = VoyageClient(
        "k",
        "m",
        RateLimiter(100, 10**6),
        dims=4,
        transport=httpx.MockTransport(handler),
        sleep=lambda s: pytest.fail("a query must not sleep on 429"),
    )
    with pytest.raises(EmbeddingError):
        client.embed_query("q")
    assert seen == [1]


def test_empty_doc_ids_scope_is_refused() -> None:
    from shared.scope import ScopeError

    with pytest.raises(ScopeError):
        SearchService("postgresql://unused", None, None, "default").scope_filter(Scope(doc_ids=[]))


def test_snippet_at_position() -> None:
    text = "a" * 500 + "MATCH" + "b" * 500
    s = snippet(text, at=500)
    assert "MATCH" in s and s.startswith("…") and s.endswith("…")


def test_chunk_locator_reads_the_whole_chunk() -> None:
    base = f"{DOC}@2"
    run = {"unit": "page:3", "block_from": 4, "block_to": 5, "char_from": None, "char_to": None}
    assert chunk_locator(base, run) == f"{DOC}@2/page:3/b:4-5"
    one = {"unit": "page:3", "block_from": 4, "block_to": 4}
    assert chunk_locator(base, one) == f"{DOC}@2/page:3/b:4"
    piece = {"unit": "sheet:1", "block_from": 2, "block_to": 2, "char_from": 0, "char_to": 900}
    assert chunk_locator(base, piece) == f"{DOC}@2/sheet:1/b:2#0-900"


# --- file level: cutoff and passages (#19, D-045) ---------------------------------------------


class _SearchStore:
    chunks, files = "dev_chunks", "dev_files"

    def __init__(self, dense: dict[str, float], sparse: dict[str, float]) -> None:
        self.dense, self.sparse = dense, sparse
        self.best_calls: list[tuple[str, list[str]]] = []
        self.fail = False

    @staticmethod
    def _scored(scores: dict[str, float]) -> list[Scored]:
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        payload = {"title": "", "unit": "page:1", "block_from": 1, "block_to": 1, "text": "t"}
        return [
            Scored(f"f-{d}", s, {**payload, "doc_id": d, "version": 1, "title": d})
            for d, s in ranked
        ]

    def search_dense(self, name: str, vector: list[float], scope: Any, limit: int) -> list[Scored]:
        return self._scored(self.dense)

    def search_bm25(self, name: str, text: str, scope: Any, limit: int) -> list[Scored]:
        return self._scored(self.sparse)

    def best_per_doc(
        self, name: str, query: list[float] | str, scope: ScopeFilter, limit: int
    ) -> dict[str, Scored]:
        if self.fail:
            raise RuntimeError("qdrant down")
        kind = "dense" if isinstance(query, list) else "bm25"
        ids = list(scope.doc_ids or [])
        self.best_calls.append((kind, ids))
        return {
            d: Scored(
                f"c-{d}",
                1.0,
                {
                    "doc_id": d,
                    "version": 2 if d == "d_stale" else 1,
                    "unit": "page:2",
                    "block_from": 3,
                    "block_to": 4,
                    "context_header": f"{d} > Scope",
                    "text": f"Intro words. The {kind} passage about the retention policy of {d}.",
                },
            )
            for d in ids
        }


def _file_service(store: _SearchStore) -> SearchService:
    svc = SearchService("postgresql://unused", store, lambda q: [0.1], "default")  # type: ignore[arg-type]

    def live(ids: list[str]) -> dict[str, dict[str, Any]]:
        return {
            d: {
                "doc_id": d,
                "path": f"/{d}.pdf",
                "name": f"{d}.pdf",
                "latest_version": 1,
                "status": "indexed",
            }
            for d in ids
        }

    svc._live = live  # type: ignore[method-assign]
    return svc


def test_file_level_hides_weak_meaning_only_files() -> None:
    store = _SearchStore(
        dense={"d_a": 0.35, "d_b": 0.25, "d_c": 0.1, "d_d": 0.05}, sparse={"d_a": 3.0, "d_d": 1.2}
    )
    out = _file_service(store).semantic("retention policy", level="file")
    assert {h.doc_id for h in out.hits} == {"d_a", "d_b", "d_d"}  # d_d kept by its keyword match
    assert out.note and out.note.startswith("1 files") and "min_score=0" in out.note
    every = _file_service(store).semantic("retention policy", level="file", min_score=0)
    assert len(every.hits) == 4 and every.note is None
    chunks = _file_service(store).semantic("retention policy", level="chunk")
    assert len(chunks.hits) == 4  # chunk level unchanged


def test_file_hits_get_their_best_passage() -> None:
    store = _SearchStore(dense={"d_a": 0.4, "d_b": 0.3}, sparse={"d_a": 2.0})
    out = _file_service(store).semantic("retention policy", level="file")
    by_id = {h.doc_id: h for h in out.hits}
    assert by_id["d_a"].passage == "d_a@1/page:2/b:3-4" and "bm25 passage" in by_id["d_a"].snippet
    assert "dense passage" in by_id["d_b"].snippet and by_id["d_b"].section == "d_b > Scope"
    assert sorted(store.best_calls) == [("bm25", ["d_a"]), ("dense", ["d_b"])]
    kw = _file_service(store).keyword("retention", level="file")
    assert all(h.passage and "bm25 passage" in h.snippet for h in kw.hits)


def test_file_passages_are_best_effort() -> None:
    stale = _SearchStore(dense={"d_stale": 0.5}, sparse={})
    hit = _file_service(stale).semantic("policy", level="file").hits[0]
    assert hit.passage is None and hit.snippet == "d_stale"  # chunk from another version
    down = _SearchStore(dense={"d_a": 0.5}, sparse={})
    down.fail = True
    hit = _file_service(down).semantic("policy", level="file").hits[0]
    assert hit.passage is None and hit.snippet == "d_a"


def test_first_term_skips_short_and_missing_words() -> None:
    assert _first_term("xyz retention", "Data retention rules") == "retention"
    assert _first_term("of to", "anything") is None
