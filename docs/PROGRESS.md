# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 5 — chunk, index and search (Phases 0–4 done, D-016, D-019, D-025, D-034, D-039)
- **Status:** Phase 4 done (`docs/phases/phase-4.md`). Phase 5 built on branch `phase-5` (276 unit tests; T3 review: nothing critical, 8 important fixed); not deployed — needs the [USER] keys first
- **Blocked on:** nothing
- **Side track (D-043, user request):** up to 5 users with private workspaces, first 5 auto-admitted (once), then manual add/remove via `/internal/users` + `scripts/users.py` / `manage-users` workflow, cap 10 — built on branch `multi-user` (stacked on `file-download`), 306 unit tests green, T3 review done (no high; fixes in); exit test `test_phase_5a.py` written, not run. Then [USER]: deploy, sign in first, turn on WorkOS self sign-up (`docs/runbooks/manage-users.md`)
- **Side track (D-042, user request):** file download — MCP `download_file` + REST `GET /v1/files/{id}/download` (10-minute presigned B2 link, attachment only); branch `file-download`, unit-tested; check live after deploy
- **Side track (D-035, user request):** hosted web app on Vercel (`web/`) with sign-in and a stored-files list; API `GET /v1/files` + CORS for `WEB_APP_URL`. Merged to `main` (PRs #8, #9); [USER] setup in `docs/runbooks/web-app-setup.md` (Vercel project, `WEB_APP_URL` on Render, B2 CORS); T3 auth review done (no high/medium, lows fixed); then a live sign-in check
- **Next:** on approval: chunker + collections (parallel) → stage 5 → search tools → evals and exit test

## Phase 5 checklist (`‖` = parallel; design `docs/phases/phase-5-design.md`)

- [x] [USER] Phase 5 design and golden set approved (D-040)
- [ ] [USER] Before merging Phase 5: `VOYAGE_API_KEY` on Render `deephold-api-dev`; GitHub `dev`: variable `QDRANT_URL`, secrets `QDRANT_API_KEY`, `VOYAGE_API_KEY` (`docs/runbooks/phase-5-setup.md`)
- [ ] [USER] Only if Voyage's no-card rate limit (~3 req/min) blocks search: add a payment method in Voyage (grant stays free)
- [x] T3 Design approval → D-040
- [x] T2 Stage 4 chunker + `chunks` table (migration 0005: trigram index on `blocks.text`, query-embedding cache, backfill of `chunk` jobs); checked on all 19 samples (≤ 512 tokens, exact rebuild, full coverage)
- [x] T2 Qdrant `{env}_chunks` / `{env}_files` (`shared/vectors.py`), created on first use with payload indexes and int8 quantisation
- [x] T2 Stage 5 (`workers/stage5.py`, `shared/embeddings.py`): Voyage with a rate limiter, BM25 via Qdrant inference, copies reuse vectors, old-version cleanup, delete/restore flag
- [x] T3 `semantic_search` + scope pre-filter (`shared/search.py`, `api/search_tools.py`)
- [x] T2 `keyword_search` (bm25 in Qdrant; exact/phrase/regex in Postgres)
- [~] T2 `evals/run.py` recall@5 per mode; `tests/exit/test_phase_5.py` (recall ≥ 15/20, scope never leaks, exact IDs, deleted never shown) — written; nothing run against Qdrant/Voyage yet
- [ ] T3 Fresh-agent verification + review; Phase 5 report; gate decision (embedding model and vector size)

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- User access: moved forward to mid-phase 5a (D-043). Still parked: admin UI, OAuth-based admin role, per-workspace upload quotas, hard purge of a removed user's workspace, deploy-api waiting for migration 0006.
- Query-catalogue: numeric scope filters (Phase 6/8) and department/owner (Phase 6) accepted (D-023); email, HTML/VTT/SRT, images not now.
- Scheduled job sweep: not now (D-033); revisit in Phase 9 or if a job sits queued over a day.
- Clean-up of `pending_upload` versions that are never confirmed (and their B2 objects).
- Each exit-test run leaves 21 soft-deleted test files (rows + B2 bytes) under `/_exit/phase3/`; add a hard purge for test data before it matters.
- `find_files` fuzzy mode scores every row instead of using the trigram index; fine at catalog sizes now.

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. From Phase 3 each run also uploads 21 small files to B2 (KBs) and runs stage 1 on the worker. ~20 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
