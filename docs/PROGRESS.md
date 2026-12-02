# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 5 — chunk, index and search (Phases 0–4 done, D-016, D-019, D-025, D-034, D-039)
- **Status (2026-12-02):** Phase 5 merged and deployed to dev (PR #13), plus side tracks D-042 (PR #15) and D-043 (PR #16). Exit-tests on `main` after PR #16 (run 46797009409): **26/26 green, no skips**, Phase 5 and 5a included. The run before (46716863058, after PR #15) failed Phase 1 on Voyage `429` in `/health/deep` and Phase 4 on files stuck at `metadata_extracted` for 420 s — the Voyage no-card rate limit can make runs flaky
- **Blocked on:** nothing; needs 2 more green runs in a row for the gate
- **Side track D-043 (deployed):** up to 15 auto-admitted users (D-046) with private workspaces, then manual add/remove (`docs/runbooks/manage-users.md`). Exit test `test_phase_5a.py` green once on `main`. [USER] next: sign in first as owner; turn on WorkOS self sign-up once it is green 3 in a row
- **Side track D-042 (deployed):** file download — MCP `download_file` + REST `GET /v1/files/{id}/download`; check live
- **Side track D-035 (merged):** hosted web app on Vercel (`web/`); `/upload` on Render serves the same page. [USER] Vercel project, `WEB_APP_URL` (still empty in `render.yaml`) and B2 CORS (`docs/runbooks/web-app-setup.md`)
- **Agent feedback (2026-12-02):** 10 tool gaps checked; 5 small fixes proposed before the gate (A1–A5), the rest mapped to Phases 6–9 or a gate decision — `docs/phases/phase-5-agent-feedback.md`. Awaiting approval
- **Next:** 3 green exit-test runs in a row → fresh-agent verification → Phase 5 report and gate

## Phase 5 checklist (`‖` = parallel; design `docs/phases/phase-5-design.md`)

- [x] [USER] Phase 5 design and golden set approved (D-040)
- [x] [USER] `VOYAGE_API_KEY` on Render `deephold-api-dev`; GitHub `dev`: `QDRANT_URL`, `QDRANT_API_KEY`, `VOYAGE_API_KEY` (`docs/runbooks/phase-5-setup.md`) — the Phase 5 exit test runs (no skips)
- [ ] [USER] Voyage's no-card rate limit (~3 req/min) slows indexing and has failed the Phase 1 health check once: add a payment method in Voyage (the 200M-token grant stays free), or decide to accept it
- [x] T3 Design approval → D-040
- [x] T2 Stage 4 chunker + `chunks` table (migration 0005: trigram index on `blocks.text`, query-embedding cache, backfill of `chunk` jobs); checked on all 19 samples (≤ 512 tokens, exact rebuild, full coverage)
- [x] T2 Qdrant `{env}_chunks` / `{env}_files` (`shared/vectors.py`), created on first use with payload indexes and int8 quantisation
- [x] T2 Stage 5 (`workers/stage5.py`, `shared/embeddings.py`): Voyage with a rate limiter, BM25 via Qdrant inference, copies reuse vectors, old-version cleanup, delete/restore flag
- [x] T3 `semantic_search` + scope pre-filter (`shared/search.py`, `api/search_tools.py`)
- [x] T2 `keyword_search` (bm25 in Qdrant; exact/phrase/regex in Postgres)
- [~] T2 `evals/run.py` recall@5 per mode; `tests/exit/test_phase_5.py` (recall ≥ 15/20, scope never leaks, exact IDs, deleted never shown) — green on `main` (run 46797009409); needs 3 in a row with all earlier exit tests green
- [ ] T3 Fresh-agent verification + review; Phase 5 report; gate decision (embedding model and vector size)

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- User access: built in mid-phase 5a (D-043). Still parked: admin UI, OAuth-based admin role, per-workspace upload quotas, hard purge of a removed user's workspace, deploy-api waiting for migration 0006.
- Query-catalogue: numeric scope filters (Phase 6/8) and department/owner (Phase 6) accepted (D-023); email, HTML/VTT/SRT, images not now.
- Scheduled job sweep: not now (D-033); revisit in Phase 9 or if a job sits queued over a day.
- Clean-up of `pending_upload` versions that are never confirmed (and their B2 objects).
- Each exit-test run leaves 21 soft-deleted test files (rows + B2 bytes) under `/_exit/phase3/`; add a hard purge for test data before it matters.
- `find_files` fuzzy mode scores every row instead of using the trigram index; fine at catalog sizes now.

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. From Phase 3 each run also uploads 21 small files to B2 (KBs) and runs stage 1 on the worker. From Phase 4 each run parses a deck, a PDF and a scan (~9 LlamaParse credits); from Phase 5 it embeds the new chunks and test queries with Voyage — small in tokens, but the no-card rate limit (~3 requests/min) is now the binding limit. Storage and compute stay negligible against every free limit. Render: build minutes and short awake periods.
