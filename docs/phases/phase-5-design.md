# Phase 5 design — chunks, indexes and search (for approval)

Status: **proposal, awaiting user approval** (T3). Covers plan.md Phase 5 and design.md §Indexes,
§Agent tool surface. Differences from design.md are marked **Δ**; on approval they go into
design.md and DECISIONS (D-040).

## 1. Pipeline order

Stage 3 (tagging) is Phase 6. **Δ** Until then stage 4 (`chunk`) follows `parse` directly:
`parsed → chunked → indexed`. When tagging lands it runs before `chunk`, and tags already indexed
are updated with Qdrant `set_payload` (no re-embedding).

Stages stay idempotent and keyed by `(doc_id, version, stage)`; reprocess gains `chunk` and
`index`. Deduplicated copies get their own points (their own path and doc_id), with vectors
copied from the source's points — no second embedding call.

## 2. Chunks (stage 4, worker, no external calls)

- Built from `blocks`, **within one unit** (a chunk never spans pages/slides/sheets), in `seq` order.
- Target ≈ 350 tokens, hard max 512. Consecutive blocks are merged until the target; a heading
  starts a new chunk and is carried as context; one block over the max is split at sentence
  boundaries (tables by rows, header repeated). A slide is one chunk (title, text, notes) unless
  over the max.
- **Contextual header** (embedded with the text, design.md): `{title or file name} > {section
  label} > {unit label}`, e.g. `Q3 2026 Business Review > slide 7: Fleet Electrification Programme`.
- Neon table `chunks` (additive): `chunk_id` (`c_` + 16 hex of hash(doc, version, unit, first
  block)), `doc_id`, `version`, `unit_ord`, `block_from`, `block_to`, `seq_from`, `seq_to`,
  `context_header`, `tokens`, `text_hash`. No text column: text is rebuilt from `blocks`.
- A hit's locator is the chunk's first block (`d_…@1/slide:7/b:1`) plus `blocks: [1, 4]`;
  `read(locator, expand="unit")` or `window` gets the rest.

## 3. Indexes (stage 5, worker)

**Qdrant `{env}_chunks`** (one point per chunk of the **latest live version** only):
- Named vectors: `dense` — Voyage `voyage-4-lite`, 1024-d, cosine, int8 scalar quantisation in
  RAM (originals on disk); `bm25` — sparse, IDF modifier, computed server-side by Qdrant Cloud
  Inference (`qdrant/bm25`, already proven in Phase 1). BM25 language from the file's detected
  language (stemming for English; no stemming for others).
- Payload: `workspace`, `doc_id`, `version`, `path`, `folders` (every ancestor, e.g. `/finance/`,
  `/finance/2025/`), `name`, `type`, `unit`, `unit_kind`, `block_from/to`, `context_header`,
  `text` (for snippets), `deleted` (bool). Keyword payload indexes on `workspace`, `doc_id`,
  `type`, `folders`, `unit_kind`; bool on `deleted`.
- A new version deletes the previous version's points after the new ones are written;
  `delete_file` / `restore_file` flip `deleted` (one `set_payload` by `doc_id`).

**Qdrant `{env}_files`** (one point per live file): `dense` and `bm25` over `name + path +
headings + first ≈ 2,000 tokens` (the file summary from Phase 6 replaces the excerpt). Same
payload minus chunk fields. Serves `semantic_search(level=file)` and `keyword_search(level=file,
mode=bm25)`.

**Postgres for exact / phrase / regex:** trigram GIN index on `blocks.text` (migration 0005).
Results are blocks, mapped to their chunk.

## 4. Scope as a pre-filter

Scope fields become a Qdrant filter applied **inside** the search (not after):
`workspace` + `deleted=false` always; `doc_ids` → `doc_id ∈ …`; `types` → `type ∈ …`;
`paths` globs that are plain folders (`/finance/**`, `/finance/*`) → `folders` match; any other
glob, `filename`, `status` → resolved in Postgres to a doc_id set (≤ 5,000; more → error asking
to narrow) and passed as `doc_id ∈ …`. Same rules for the Postgres keyword modes (scope is
already SQL there). The exit test checks single-file scope never returns another file.

## 5. Tools (MCP, `read` scope; 16 → 18 tools registered)

`semantic_search(query, mode=hybrid|dense|sparse, level=chunk|file, scope, top_k=10 (≤50),
min_score, weights={dense:1, sparse:1}, cursor, token_budget)`
- Dense: Voyage query embedding (`input_type=query`); sparse: BM25 query via Qdrant inference.
- Hybrid: top 50 from each, **weighted RRF** (`k=60`) computed by us (Qdrant's built-in RRF has
  no weights). Every hit carries `scores: {dense, sparse, fused}` (null where not retrieved).
- `min_score` applies to the mode's own score (fused for hybrid).

`keyword_search(query, level=chunk|file, mode=bm25|exact|phrase|regex, scope, top_k, cursor,
token_budget)`
- `bm25` → Qdrant sparse only. `exact` = case-insensitive substring; `phrase` = whole-word
  phrase; `regex` = POSIX, case-insensitive, validated and length-capped (as `find_files`) — all
  three in Postgres on `blocks.text`; `level=file` groups by file.

Result contract (design.md): `locator`, `snippet` (≈ 240 chars around the match, or the chunk
start), file card fields (`path`, `type`, `version`, `status`), `scores`, `next_cursor`,
`truncated` at the token budget.

## 6. Quotas and limits

- **Voyage** (to verify on the account, D-018 key is on API + worker): the 200M-token grant is
  ample, but accounts **without a payment method are rate-limited to about 3 requests and 10K
  tokens per minute**. Ingestion batches chunks (≤ 128 per call, ≤ 9K tokens) with a limiter and
  backs off on 429; a query costs one call. If the limit proves too tight for search, options
  are (a) add a card to Voyage (still free within the grant) or (b) Qdrant Cloud Inference
  MiniLM (free, weaker) for queries and ingestion. **User decision if (a).**
- **Qdrant free** (1 GB RAM, 4 GB disk): int8 vectors ≈ 1 KB per chunk in RAM → ~500K chunks.
- **Neon:** `chunks` rows are small (no text); the trigram index on `blocks.text` roughly
  doubles the text's size on disk.

## 7. Evals and exit test

- `evals/golden.json`: 20 questions over the user's 19 samples, each with the file and an exact
  answer substring; the eval resolves the substring to block locators, so it survives reparsing.
  A question is a hit when any of the top 5 hits overlaps an answer block. **[USER] approve.**
- `evals/run.py`: recall@5 for dense, sparse and hybrid, printed per question; also used for the
  "After 4" follow-up (Xberg vs LlamaParse on the Hindi PDF).
- `tests/exit/test_phase_5.py`: hybrid recall@5 ≥ 15/20 on the golden set; single-file scope
  returns only that file (for every golden question, scoped to a *different* file); deleted
  files never appear.

## 8. Decisions requested

1. Chunking rules and the "chunks never span units" rule (§2).
2. Two Qdrant collections, payload, int8 quantisation, latest-version-only (§3).
3. Exact/phrase/regex in Postgres on blocks; BM25 in Qdrant (§3, §5).
4. Weighted RRF computed by us (§5).
5. Golden set (`evals/golden.json`) — your approval or edits.
6. Voyage rate limit: proceed and measure first; decide on a card only if needed (§6).
