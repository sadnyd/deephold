# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 5 — chunk, index and search (Phases 0–4 done, D-016, D-019, D-025, D-034, D-039)
- **Status:** Phase 4 done (`docs/phases/phase-4.md`). Phase 5 design and golden set drafted, awaiting approval
- **Blocked on:** [USER] approval of `docs/phases/phase-5-design.md` and `evals/golden.json`
- **Side track (D-035, user request):** hosted web app on Vercel (`web/`) with sign-in and a stored-files list; API `GET /v1/files` + CORS for `WEB_APP_URL`. Merged to `main` (PRs #8, #9); [USER] setup in `docs/runbooks/web-app-setup.md` (Vercel project, `WEB_APP_URL` on Render, B2 CORS); T3 auth review done (no high/medium, lows fixed); then a live sign-in check
- **Next:** on approval: chunker + collections (parallel) → stage 5 → search tools → evals and exit test

## Phase 5 checklist (`‖` = parallel; design `docs/phases/phase-5-design.md`)

- [ ] [USER] Approve the Phase 5 design (chunks, collections, RRF, scope) and the golden set `evals/golden.json` (20 questions; edit freely)
- [ ] [USER] Only if Voyage's no-card rate limit (~3 req/min) blocks search: add a payment method in Voyage (grant stays free) or accept MiniLM
- [ ] T3 Design approval → D-040; update design.md
- [ ] T2 Stage 4 chunker + `chunks` table (migration 0005, also trigram index on `blocks.text`) ‖
- [ ] T2 Qdrant `{env}_chunks` / `{env}_files` collections, payload indexes, int8 quantisation ‖
- [ ] T2 Stage 5: Voyage embedding with a rate limiter, BM25 via Qdrant inference, upsert, old-version cleanup, delete/restore flags
- [ ] T3 `semantic_search` (dense/sparse/hybrid, weighted RRF, per-method scores) + scope pre-filter
- [ ] T2 `keyword_search` (bm25 in Qdrant; exact/phrase/regex in Postgres), file and chunk level
- [ ] T2 `evals/run.py` recall@5 per mode; `tests/exit/test_phase_5.py` (recall ≥ 15/20, scope never leaks)
- [ ] T3 Fresh-agent verification + review; Phase 5 report; gate decision (embedding model and vector size)

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- User access control: 50-user cap + admin endpoint to toggle access (D-024) — Phase 9; admin UI after that. Until then, access stays the `render.yaml` allowlist (D-021).
- Query-catalogue: numeric scope filters (Phase 6/8) and department/owner (Phase 6) accepted (D-023); email, HTML/VTT/SRT, images not now.
- Scheduled job sweep: not now (D-033); revisit in Phase 9 or if a job sits queued over a day.
- Raw-file download (presigned GET) for users/agents: not built; content access arrives with `read` in Phase 4.
- Clean-up of `pending_upload` versions that are never confirmed (and their B2 objects).
- Each exit-test run leaves 21 soft-deleted test files (rows + B2 bytes) under `/_exit/phase3/`; add a hard purge for test data before it matters.
- `find_files` fuzzy mode scores every row instead of using the trigram index; fine at catalog sizes now.

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. From Phase 3 each run also uploads 21 small files to B2 (KBs) and runs stage 1 on the worker. ~20 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
