# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 3 — store and find files (Phases 0–2 done, D-016, D-019, D-025)
- **Status:** Phase 3 PRs #2–#5 merged and live on dev (latest `369343c`); exit tests (Phases 0–2) green ×2 on each merge
- **Blocked on:** nothing
- **Next:** merge PR → exit tests green on main → agent part via MCP → T3 verification + security review → Phase 3 report

## Phase 3 checklist (`‖` = parallel)

Live check on dev (2026-12-01, via MCP from an allowlisted writer): `upload_file` → B2 write + confirm; stage 1 reached `metadata_extracted` in ~2 s (hash verified, `text/plain`, `en`); identical bytes at a new path → `duplicate` (no upload); same bytes, same path → `unchanged`; new bytes → version 2; `find_files` fuzzy (misspelled, score 0.5), prefix, glob, regex on path; bad regex → clear error; `list_files` path + type scope. Soft delete (2026-12-01, `3b72f6e`): deleted file hidden from list/find, shown with `include_deleted` and by `get_file`; restore refused while a new upload held the path, succeeded after it was deleted; repeat restore is a no-op. All `/_integration/` test files are now soft-deleted. Upload page (2026-12-01, `448a62e`): user signed in via AuthKit and uploaded `/connect-agents.md` through the REST presigned PUT to B2 + confirm; stage 1 then gave `text/markdown`, `en`, 75 lines. **Bug found:** the worker was asleep, the API's 5 s wake call was lost and the job sat queued until the next wake; fixed by claiming queued jobs on every worker start (`4de03cc`+). The upload page also got a retry for GETs while Render wakes (first sign-in click had failed with "Failed to fetch"). **Not yet live-tested:** REST `POST /v1/uploads` presigned PUT (needs a bearer token outside an MCP client).


- [ ] [USER] 20+ mixed, non-confidential sample files (PDF text + scanned, DOCX, PPTX, XLSX, CSV, TXT/MD, one encrypted PDF, one non-English, two near-identical names, one exact duplicate)
- [x] [USER] Decided: upload page via AuthKit (D-026), client hash + worker check (D-027), base64 `upload_file` (D-028)
- [x] [USER] WorkOS: nothing needed — AuthKit accepted the page's CIMD client and redirect URI
- [x] [USER] B2: CORS rule on the dev bucket, set with the B2 CLI (`docs/runbooks/phase-3-setup.md` §1)
- [x] T2 Catalog schema + Alembic migration: `documents`, `document_versions`, `ingestion_jobs`, status values, `pg_trgm` indexes, soft-delete columns — written (`migrations/versions/0002_catalog.py`); applied on Neon dev (verified 2026-12-01: catalog queries succeed)
- [x] T2 Shared `Scope` + result contract (cursor, token budget): `shared/models.py`, `shared/scope.py`
- [ ] T2 Upload API: presigned B2 PUT, confirm, SHA-256 dedup, new version on same path, job row + worker wake ‖ — built (`shared/uploads.py`, `shared/blobstore.py`, `api/uploads_api.py`; `POST /v1/uploads`, `POST /v1/uploads/{doc_id}/{version}/confirm`), unit-tested with fakes; not yet run against Neon/B2; worker `/internal/jobs/wake` arrives with stage 1
- [ ] T2 Stage 1 worker: claim job, sniff type, counts, embedded props, language, OCR/encryption flags → `metadata_extracted` ‖ — built (`workers/stage1.py`, `workers/jobs.py`, `POST /internal/jobs/wake`; deps pypdf, defusedxml, langdetect), unit-tested on generated PDF/DOCX/PPTX/XLSX/text samples; not yet run on Render/Neon/B2
- [ ] T2 MCP tools `list_files`, `find_files` (exact/prefix/glob/regex/fuzzy), `get_file` ‖ — built (`shared/catalog.py`, `api/file_tools.py`), unit-tested with a fake catalog; SQL not yet run against Neon dev (needs migration 0002 deployed + integration test)
- [x] T2 Soft delete + restore — built and live-checked on dev (D-029: REST `/v1/files` + MCP `delete_file` / `restore_file`, `list_files(include_deleted)`)
- [ ] T2 MCP `upload_file` (write scope) — built (`api/file_tools.py`; base64, 10 MB cap checked before decoding, D-028), unit-tested; not yet run against Neon/B2
- [x] T1 Upload web page — `/upload` (`api/upload_page.py`, `api/static/upload/`; AuthKit code + PKCE via CIMD client, server-side code exchange, strict CSP); live: user signed in and uploaded a file
- [x] [USER] GitHub `dev` environment: `DATABASE_URL`, `B2_KEY_ID`, `B2_APPLICATION_KEY` secrets + `B2_ENDPOINT`, `B2_BUCKET` variables (`docs/runbooks/phase-3-setup.md` §4)
- [x] T2 `tests/exit/test_phase_3.py` (D-031/D-032, automated part) — all exit tests (Phases 0–3, 12) green 3× in a row from `phase-3` against dev: runs 46632706657, 46632955413, 46633208382 (API time max 0.68 s at 63 ms RTT, 0.10 s at 6 ms; B2 PUT max 2.4 s). Fixes found on the way: Neon pooling + fewer round trips, B2 client reuse, B2 PUT retry on stall/500/503 (test + page)
- [ ] Agent part of the exit test via MCP, recorded in `docs/phases/phase-3.md`
- [ ] T3 Fresh-agent verification + security review (upload auth, presigned URLs, regex input; `/mcp` has no request-body size limit, so a huge `upload_file` call is read into memory before the 10 MB check)

Phases 0–2: done and approved (D-016, D-019, D-025); reports in `docs/phases/`.

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- User access control: 50-user cap + admin endpoint to toggle access (D-024) — Phase 9; admin UI after that. Until then, access stays the `render.yaml` allowlist (D-021).
- Query-catalogue: numeric scope filters (Phase 6/8) and department/owner (Phase 6) accepted (D-023); email, HTML/VTT/SRT, images not now.
- Scheduled job sweep (D-015: GitHub Actions `schedule` → `/internal/jobs/wake`) to pick up jobs whose wake call was lost; the cadence costs Actions minutes on a private repo — decide before the Phase 3 gate.
- Clean-up of `pending_upload` versions that are never confirmed (and their B2 objects).
- Each exit-test run leaves 21 soft-deleted test files (rows + B2 bytes) under `/_exit/phase3/`; add a hard purge for test data before it matters.
- `find_files` fuzzy mode scores every row instead of using the trigram index; fine at catalog sizes now.

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. ~7 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
