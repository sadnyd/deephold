# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 4 — parse and read exact text (Phases 0–3 done, D-016, D-019, D-025, D-034)
- **Status:** Phase 3 merged and live on dev (`07ec953`); exit tests (Phases 0–3) green on `main`. Phase 3 review fixes on branch `phase-4` (not yet merged/deployed); Phase 4 build not started
- **Blocked on:** nothing; sample files wanted before the gate
- **Side track (D-035, user request):** hosted web app on Vercel (`web/`) with sign-in and a stored-files list; API `GET /v1/files` + CORS for `WEB_APP_URL`. Built and unit-tested on branch `web-ui`; [USER] setup in `docs/runbooks/web-app-setup.md` (Vercel project, `WEB_APP_URL` on Render, B2 CORS); T3 auth review done (no high/medium, lows fixed); then a live sign-in check
- **Next:** merge `phase-4` (review fixes + LlamaParse key check), exit tests green ×3 → locator + `units`/`blocks` design for approval → stage 2 slice

## Phase 4 checklist (`‖` = parallel; `docs/runbooks/phase-4-setup.md`)

- [x] [USER] LlamaParse account (free, no card) + `LLAMA_CLOUD_API_KEY` on `deephold-worker-dev` and GitHub `dev` (runbook §1) — added 2026-12-01; worker `/health/deep` now checks it with a credit-free call (`02ac525`), verified live once deployed
- [ ] [USER] 20+ non-confidential sample files incl. a 7+ slide deck with notes, scans, DOCX with headings, multi-sheet XLSX (runbook §2)
- [x] T2 Spike: Xberg on the worker (2026-12-01, local, `xberg==1.5.4`): no dependencies, 75 MB Linux wheel / 134 MB installed. OCR off, pages + document structure on: 10-slide PPTX, DOCX with headings/list/table, 2-sheet XLSX, 60-page PDF with tables each < 0.1 s, peak RSS 49–58 MB (fits 512 MB). Units: slides (with `speaker_notes`), sheets (`sheet_name`), pages; blocks: heading (with level), paragraph, list/list_item, table, each with its page. A scanned (image-only) page comes back `is_blank` with no text → that page goes to LlamaParse. API is async (`await xberg.extract(...)`). Re-check memory on Render with real samples
- [ ] T3 Locator + `units` / `blocks` schema and migration; parsed JSON layout in B2 (`{env}/parsed/...`) — design first, user approval (data model)
- [ ] T2 Stage 2 on the worker: Xberg text-and-structure, one file at a time, size/time caps, resumable, `parsed` / `failed`; re-check the SHA-256 before parsing (Phase 3 review) ‖
- [ ] T2 LlamaParse fallback: scanned pages, Xberg errors/timeouts, unstructured layouts; credit counting ‖
- [ ] T2 `get_file` outline (units + sections with locators); MCP `read(locator, expand, window, max_tokens)`
- [ ] T2 Reprocess endpoint (re-run from a stage; parser version recorded)
- [ ] T2 `tests/exit/test_phase_4.py`: outline of a deck, read slide 7, expand to section, exact text with locator
- [ ] T3 Fresh-agent verification + review; Phase 4 report; gate decisions (Xberg quality, LlamaParse share, parsing in its own service?)

Phases 0–3: done and approved (D-016, D-019, D-025, D-034); reports in `docs/phases/`.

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
