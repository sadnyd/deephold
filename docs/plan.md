# Deephold — Phased Implementation Plan

> Repo copy of the living doc: https://claude.ai/artifact/Txrz4pYmF8grCzeRXnRjXn
> Last synced: 2026-12-02 (repo copy updated to the build; the living doc may lag). Current phase and status live in `PROGRESS.md`, not here.

![Phase map](img/phase-map.png)

## How the phases work

- Each phase ships something that works on its own.
- Each phase has one exit test, run against the deployed system (`tests/exit/test_phase_N.py`).
- A gate after every phase: continue, reorder or stop. Later phases are plans, not commitments.
- Build on, never rebuild: phases add; they do not reshape earlier work.
- Cloud only, including development: GitHub + Actions + Codespaces; nothing runs on a laptop.
- Re-run all earlier exit tests at every gate.

## Foundation

### Phase 0 — Accounts, repository and deployment pipeline

Goal: every account exists, secrets are stored safely, a push to GitHub deploys to the cloud.

- [x] [USER] Create accounts: Render, Backblaze B2, Neon, Qdrant Cloud, WorkOS, Voyage AI, Groq (LlamaParse in Phase 4). No card on any (D-011, D-013, D-015).
- [x] [USER] Pick one geography for all regions; record in `DECISIONS.md`.
- [x] [USER] Create resources: B2 bucket (`raw/`, `parsed/`), Neon project, free Qdrant cluster, Render Blueprint (API + worker services).
- [x] [USER] Store keys in Render environment variables and GitHub Actions secrets. No key in the repo.
- [x] Repo with `api/` (Render) and `workers/` (Render worker service); CI and deploy workflows on push to `main`.
- [x] Placeholder `/health` on both Render services.

Exit test: a commit to `main` deploys both units; `GET /health` returns `ok` from the public URL; the worker's `/health` returns `ok`.

### Phase 1 — Connectivity verification

- [x] `/health/deep`: one round trip per service with pass/fail and latency — B2 put/get/delete; Neon `SELECT 1` + scratch table; Qdrant scratch collection with dense + BM25, upsert, hybrid query, delete; API → worker call that writes to B2 and Neon; Voyage embed; Groq JSON completion.
- [x] Same checks from inside the worker service. (API checks only the services it uses — D-018.)
- [x] Alembic migrations with empty baseline.
- [x] Structured logging with `request_id` flowing API → workers.

Exit test: `/health/deep` green from the API and from the worker, three runs in a row.

### Phase 2 — MCP server and agent auth, end to end

- [x] MCP server (official Python SDK, streamable HTTP) at `/mcp`.
- [x] WorkOS AuthKit as OAuth server; protected-resource metadata; bearer token verification.
- [x] Tool `ping`: caller identity + health summary.
- [x] Scope model (granted server-side, D-020) `read`, `write`, `metadata:write`.
- [x] Connection guides: Claude Code, Codex, Copilot, Cursor.

Exit test: two harnesses sign in, list tools, call `ping`; unauthenticated request refused.

## Core layer

### Phase 3 — Store and find files

- [x] Catalog schema: `documents`, `document_versions`, `ingestion_jobs`, status values.
- [x] Upload API: presigned B2 PUT URL, confirm, SHA-256 dedup, versions on same path.
- [x] Upload web page + MCP `upload_file`.
- [x] Stage 1 (worker): type sniffing, counts, embedded properties, language, OCR/encryption flags.
- [x] Soft delete and restore.
- [x] Tools `list_files`, `find_files` (exact, prefix, glob, regex, fuzzy via `pg_trgm`), `get_file` (metadata + status).
- [x] Shared `scope` and result contract (cursor, token budget).

Exit test: 20 mixed files upload with the API's own time (begin + confirm) < 1 s each, (D-032); the client's PUT to B2 is reported, not gated; agent lists them, fuzzy-finds one by a misspelled name, sees status reach `metadata_extracted`.

### Phase 4 — Parse and read exact text

- [x] Stage 2 on Render: Xberg (text-and-structure mode, ML models off) into units and blocks; one file at a time, size/time caps; resumable jobs (D-014).
- [x] Parsed JSON in B2; `units`/`blocks` in Neon with locators.
- [x] LlamaParse fallback for scanned pages and Xberg errors/timeouts (D-038); unstructured layouts deferred to Phase 5 evals (D-036).
- [x] `get_file` outline; MCP `read(locator, expand, window, max_tokens, cursor)`.
- [x] Reprocess endpoint (`POST /internal/reprocess`).

Exit test: agent opens a deck outline, reads slide 7, expands to its section, quotes exact text with locator.

### Phase 5 — Chunk, index and search

Design: `docs/phases/phase-5-design.md` (D-040). Built and deployed to dev; gate pending.

- [x] Stage 4 chunking with contextual headers (`chunks` table in Neon, no text column).
- [x] Stage 5: Voyage dense + Qdrant BM25 in one collection (`{env}_chunks`); payload indexes for scope fields; int8 quantisation.
- [x] File-level Qdrant collection (`{env}_files`).
- [x] `keyword_search` (BM25 in Qdrant; exact/phrase/regex in Postgres over `blocks.text`) at file and chunk level.
- [x] `semantic_search` dense/sparse/hybrid, weighted RRF, weights, `min_score`, per-method scores.
- [x] Scope as a filter inside the Qdrant query.
- [x] Golden set: 20 questions with answer locators (`evals/golden.json`, `evals/run.py`).

Exit test: hybrid recall@5 ≥ 15/20; single-file scope never leaks other files; exact IDs found; deleted files never shown.

### Mid-phase 5a — Multiple users, private workspaces (side track, D-043)

Moved forward from Phase 9 at the user's request. Spec: `docs/phases/phase-5a-users.md`.

- [x] Neon `users` + `user_events` (migration 0006); replaces the `MCP_*_SUBJECTS` allowlist (D-021).
- [x] First 15 sign-ins ever auto-admitted as `writer`, then a waitlist; `MAX_USERS` = 20 active (D-046; was 5 / 10).
- [x] One private workspace per user (owner keeps `default`); every tool and REST route uses the caller's workspace.
- [x] `/internal/users*` admin endpoints, `scripts/users.py`, `manage-users` workflow.
- [ ] [USER] Owner signs in first; WorkOS self sign-up on after the exit test is green 3 runs in a row (green once so far).

Exit test (`tests/exit/test_phase_5a.py`): admission and seat cap hold under a concurrent sign-in burst; two workspaces see none of each other's files.

## Enrichment

### Phase 6 — Metadata extraction and tagging

- [ ] Taxonomy tables + synonyms; seed taxonomy.
- [ ] Stage 3 deterministic pass; Groq LLM pass with taxonomy-constrained JSON; reconciliation with source, confidence, tagger version.
- [ ] Fiscal year April–March default.
- [ ] Chunk-level metadata to Qdrant payloads; file summaries to file-level collection.
- [ ] Review queue page; Groq rate limiter and backlog.
- [ ] `list_tags`, `similar_files`; tag, period, entity filters in `scope`.

Exit test: 27/30 spot-checked files have correct type and period; "finance files for FY2025" returns the right files.

### Phase 7 — Tables, entities and cross-file links

- [ ] Tables to Parquet in B2 + `structured_tables`.
- [ ] `describe_tables`, read-only `query_table` (DuckDB in the worker, row/time caps).
- [ ] Entity normalisation; `entities`, `chunk_entities`.
- [ ] Link graph (versions, near-duplicates, mentions, references); `find_related`.

Exit test: the design-doc walkthrough runs end to end with citations.

### Phase 8 — Agent metadata write-back

- [ ] `update_metadata`, `metadata_history` with field rules, evidence check, taxonomy, caps, soft removal, `if_revision`.
- [ ] Auto-apply vs propose per agent; review queue integration.
- [ ] Custom field registry with admin approval.
- [ ] Precedence on re-runs; `stale` flags.

Exit test: evidenced fix applies; un-evidenced edit rejected; fix survives re-tag; revert works.

## Hardening

### Phase 9 — Security, audit, evaluation and operations

- [x] Workspace isolation and user access control — done early in mid-phase 5a (D-043, replaces D-024's design). Still to do here: admin UI, OAuth-based admin role, per-workspace quotas, hard purge of a removed user's workspace.
- [ ] Server-side permission filters below the workspace (per file or section, D-009).
- [ ] Audit log of every tool call.
- [ ] Status events (webhook or SSE).
- [ ] Auto re-index on parser/tagger/embedder version change.
- [ ] Observability incl. usage against free-tier limits.
- [ ] Evaluation in CI (50+ questions).
- [ ] Scheduled Neon catalog export to B2.
- [ ] Optional reranker if evals justify it.

Exit test: every call audited; usage dashboard shows consumption vs limits; isolation tests (Phase 5a) still green.

## Additions from the query catalogue (decided at the Phase 2 gate, D-023)

From `query-catalogue.md`. **Accepted:** numeric scope filters, department/owner. **Not now:** email, HTML/VTT/SRT, images.

| Addition | Phase | Decision |
| --- | --- | --- |
| Email files (EML, MSG): body + attachments as linked files | 4 (parse), 7 (links) | Not now |
| HTML, VTT/SRT transcripts, standalone images (OCR) | 4, and Phase 3 test set | Not now |
| Numeric range filters and custom fields in `scope` (e.g. amount > 1 lakh) | 6 or 8 | Accepted |
| Department / owner as a taxonomy field | 6 | Accepted |

## Decisions to make between phases

| Gate | Decide |
| --- | --- |
| After 1 | ~~Final region for every service~~ — decided: D-012 (US East) |
| After 2 | ~~Which harnesses to support first; accept query-catalogue additions~~ — decided: D-022, D-023 (plus D-024, user access control) |
| After 3 | ~~Scheduled job sweep (lost wake calls)~~ — decided: D-033 |
| After 4 | ~~Xberg quality; LlamaParse share; parsing service~~ — decided: D-039 |
| After 5 | Embedding model and vector size |
| After 6 | Taxonomy owner and review cadence |
| After 7 | Write-back now, or straight to hardening |
| After 8 | ~~Who the second user is~~ — answered early by D-043 (up to 10 users, private workspaces) |
