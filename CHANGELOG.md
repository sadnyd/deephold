# Changelog

One section per phase or side track. Newest first.

## 2026-12-02 — more automatic sign-ins (D-046; not deployed)

**Changed**
- `AUTO_ADMIT_LIMIT` 5 → 15 and `MAX_USERS` 10 → 20 (`render.yaml`, `shared/config.py` defaults, `.env.example`, docs).

## 2026-12-02 — selective file-level search with passages (D-045, #19; not deployed)

**Changed**
- `semantic_search` with `level=file` hides files that match only weakly by meaning (no keyword match and dense score below 0.2) unless `min_score` is given; `note` reports how many were hidden. `min_score=0` shows every file.
- File-level hits (`semantic_search`, and `keyword_search` in `bm25` mode) take their snippet from the file's best-matching passage instead of the title, and carry that passage's locator in a new `passage` field.

**Added**
- `VectorStore.best_per_doc` (Qdrant grouped query by `doc_id`). Unit tests for the cutoff and passages; Phase 5 exit check that file hits carry a readable passage and an unrelated query hides weak files.

## 2026-12-02 — search hits read their whole passage (D-044, #18; not deployed)

**Changed**
- Locators accept a block run, `…/page:3/b:4-6`. A chunk-level search hit's `locator` covers every block of its chunk, so `read` on a hit returns the whole passage instead of its first block. Single-block locators are unchanged.
- `read`, `semantic_search` and `keyword_search` descriptions say so.

**Fixed**
- `read` with `expand=block` or `unit` could return blocks of another page when the parser revisited an earlier page (block seqs interleave); rows now stay in the unit asked for. Found by the T3 review.

**Added**
- Unit tests for block ranges; Phase 5 exit check that reading any hit's locator returns exactly its `blocks`.

## 2026-12-02 — multiple users, private workspaces (D-043, PR #16; deployed to dev)

**Added**
- Neon `users` and `user_events` tables (migration 0006). Each user has a private workspace; the owner (`OWNER_USER_ID`) keeps `default`.
- Automatic admission of the first 5 sign-ins ever (`AUTO_ADMIT_LIMIT`), then a waitlist; `MAX_USERS` (10) active users at most.
- `/internal/users` (internal token): list, add/approve/restore, change role, remove (soft). `scripts/users.py` and the `manage-users` GitHub workflow call it. Runbook `docs/runbooks/manage-users.md`.
- `ping` reports `access` (`active` / `waiting`) and role; it no longer needs the `read` scope.
- Exit test `tests/exit/test_phase_5a.py`.

**Changed**
- Every MCP tool and REST route works in the caller's workspace; another user's file answers "not found". `Catalog`, `ParsedReader` and `SearchService` take a required `workspace`.
- `POST /internal/reprocess` takes an optional `workspace` (default `default`).

**Removed**
- `MCP_READER_SUBJECTS` / `MCP_WRITER_SUBJECTS` allowlist (D-021, superseded). Anyone on it other than the owner now gets a private workspace and no longer sees `default`.

**Security review (T3, fresh agent):** no high. Fixed: emails masked in the CLI/Actions output (M1); restore could re-queue another workspace's index job (L1); sign-ins refused when `OWNER_USER_ID` is unset, and an owner row outside `default` is logged (L2). Accepted: deploy ordering (L3, runbook step), writers by default with shared quotas (L4, D-043 Q3), 30 s revocation lag across processes (L5), shared query-embedding cache (L6, query vectors only).

## 2026-12-01 — file download (D-042, PR #15; deployed to dev)

**Added**
- MCP `download_file(doc_id, version?)` and REST `GET /v1/files/{doc_id}/download` (`read` scope): a 10-minute presigned B2 GET link with name, size, type and SHA-256; `Content-Disposition: attachment` and the stored type fixed by the signature.
- Deleted files, unconfirmed versions and bytes that failed the stage-1 hash check are refused; `verified` is true only once stage 1 checked the bytes and the upload link has expired.

## Phase 5 — 2026-12-01 (chunk, index and search; PRs #13, #14; deployed to dev, gate pending)

**Added**
- Stage 4 (`workers/stage4.py`): structure-aware chunks (~350 tokens, max 512, never across units) with contextual headers; migration 0005 adds `chunks`, a trigram index on `blocks.text`, an embedding cache and backfilled chunk jobs.
- Stage 5 (`workers/stage5.py`, `shared/vectors.py`, `shared/embeddings.py`): Voyage `voyage-4-lite` dense + Qdrant BM25 in `{env}_chunks` / `{env}_files`, int8 quantisation, rate limiter, copies reuse vectors, stale points removed.
- MCP `semantic_search` (hybrid weighted RRF, dense, sparse; per-method scores) and `keyword_search` (bm25 in Qdrant; exact/phrase/regex in Postgres); scope as an in-search filter (D-040).
- Golden set `evals/golden.json` (20 questions), `evals/run.py` (recall@k per mode), Phase 5 exit test.
- MCP server instructions describing the search tools and `read`.

**Changed**
- Pipeline `parsed → chunked → indexed`; reprocess knows the new stages; delete/restore update the index.
- The API holds `VOYAGE_API_KEY` (query embeddings) and checks it in `/health/deep`; Phase 3/4 exit tests accept later statuses (D-041).

## Phase 4 — 2026-12-01 (parse and read exact text)

**Added**
- Locators `d_…@v/unit/b:N#start-end` and `units` / `blocks` tables (D-036, migration 0003).
- Stage 2 on the worker: Xberg text-and-structure parse into pages, slides (with speaker notes and PowerPoint sections), sheets (50-row table blocks) and sections; parsed JSON in B2 `parsed/`.
- LlamaParse v2 fallback for blank PDF pages and PDFs Xberg cannot read, with a monthly credit budget (D-038, migration 0004).
- MCP `read(locator, expand, window, max_tokens, cursor)` and an outline in `get_file`.
- `POST /internal/reprocess` to re-run a version from a stage.
- Phase 4 exit test; deck and scanned-PDF sample generators.

**Changed**
- Phase 3 exit test accepts statuses past stage 1 (D-037).
- Job lease 900 s; jobs whose version moved on are skipped.

## 2026-12-01 — hosted web app (D-035, PRs #8, #9; Vercel setup pending)

**Added**
- `web/`: static upload + file-browser site for Vercel (AuthKit sign-in as a second CIMD client, fuzzy search, sort, show deleted, paging).
- `GET /v1/files` (`read` scope): catalog listing or fuzzy name search for the site.
- `WEB_APP_URL` setting: CORS for that origin only; the token pass-through accepts its redirect.
- `/upload` on the API now serves the same page (`web/src/`), so it also lists stored files; `api/static/upload` removed.

## Phase 3 — 2026-12-01 (store and find files)

**Added**
- Catalog in Neon (`documents`, `document_versions`, `ingestion_jobs`, `pg_trgm`) and the shared `scope` + result contract (cursors, token budget).
- Upload: `POST /v1/uploads` → presigned B2 PUT → confirm; SHA-256 dedup, versions on the same path (D-026, D-027).
- `/upload` web page with AuthKit sign-in (PKCE, CIMD client, strict CSP) (D-030).
- MCP tools `list_files`, `find_files` (exact, prefix, glob, regex, fuzzy), `get_file`, `upload_file` (base64, 10 MB, D-028), `delete_file`, `restore_file`; REST soft delete/restore (D-029).
- Stage 1 on the worker: type sniffing, page/slide/sheet counts, embedded properties, language, OCR/encryption flags, hash re-check; Neon job queue with lease and retry.
- Phase 3 exit test (D-031, D-032).

**Fixed / improved**
- Worker claims queued jobs on every start (a wake call was lost while it slept).
- Neon connection pool and ~5 round trips per upload instead of ~18; B2 client reuse.
- B2 PUT retried on a stall or 500/503 (upload page and exit test); page retries GETs while Render wakes.

**Fixed (security review)**
- Request bodies capped before auth/parsing (413); re-upload after a failed version; dedup only reuses hash-checked bytes; crash-looping jobs now fail after `max_attempts`; lease-guarded job writes; transient errors stored by type only.

## Phase 2 — 2026-12-01 (MCP server and agent auth)

**Added**
- MCP server at `/mcp` (official MCP SDK 2.x, stateless streamable HTTP) with WorkOS AuthKit OAuth: CIMD/DCR client registration, RS256 JWT verification (issuer, audience, expiry), protected-resource and authorization-server discovery.
- `ping` tool (caller identity, scopes, server status); server-side scopes `read` / `write` / `metadata:write`.
- Explicit user allowlist, fail closed (D-021).
- Connection guides for Claude Code, Codex, Cursor and VS Code/Copilot; Phase 2 exit test.

**Fixed (security review)**
- Any AuthKit user could get `read` (now allowlist); AS-metadata proxy hardened.

## Phase 1 — 2026-12-01 (connectivity verification)

**Added**
- `/health/deep` on API and worker: real round trips to B2, Neon, Qdrant (dense + server-side BM25 hybrid), Voyage, Groq; API → worker round trip with `request_id` forwarded. Protected by `INTERNAL_API_TOKEN`; least-privilege keys per service (D-017, D-018).
- JSON structured logs with `request_id`; Alembic with empty baseline, run on worker start.
- Phase 1 exit test; exit tests also run daily.

**Fixed (security review)**
- Non-ASCII `Authorization` header returned 500 (now 401); Neon password / DB URLs scrubbed from errors; cleanup no longer masks errors; Alembic connect timeout.

## Phase 0 — 2026-12-01 (code complete, awaiting cloud setup)

**Added**
- Project scaffold: single repo, `uv` lockfile, ruff, mypy (strict on `api/` and `shared/`), pytest.
- `api/`: FastAPI app with `GET /health`, deployed to Render free web services (`render.yaml`; runtime deps from `uv.lock`).
- `workers/`: FastAPI worker service with `GET /health`, a second Render free web service (Modal dropped, D-015).
- GitHub Actions: `ci`, `deploy-api` (Render deploy hook after CI, waits for `/health` to report the commit), `deploy-workers` (Render deploy hook, same pattern), `exit-tests`.
- Codespaces devcontainer.
- Docs: design, architecture, plan, query catalogue, Phase 0 runbook, progress, decisions, AGENTS.md.

**Verified in the agent workspace**
- Lint, format, type checks, 4 unit tests pass.
- Runtime-only install (as in the image) starts and serves `/health`.
- Exit tests skip cleanly without cloud credentials (they must not skip in CI).
