# Phase 3 — Store and find files

**Status:** deployed (dev, `07ec953`) · exit tests green 3× from the branch, 2× on `main` · agent part done via MCP · T3 review done, findings fixed · gate approved: go (D-034)

## Goal

A user or an agent uploads files once; Deephold stores the bytes, catalogs them, extracts basic
file metadata in the background, and agents list and find them precisely (including by a
misspelled name).

## What was built

| Path | What it is |
| --- | --- |
| `migrations/versions/0002_catalog.py` | `pg_trgm`; `documents`, `document_versions`, `ingestion_jobs`; status CHECKs (incl. `pending_upload`); one live file per path (partial unique index); jobs unique on `(doc_id, version, stage)`. |
| `shared/models.py`, `shared/scope.py` | `Scope` (paths, filename, doc_ids, types, status), `FileCard`, `FileDetail`, `Page`; glob → regex, regex length cap, opaque cursors, token budget (default 4,000, max 20,000). |
| `shared/catalog.py` | `list_files`, `find_files` (exact / prefix / glob / regex / fuzzy via `pg_trgm`), `get_file`, soft delete/restore; statement timeout; bad regex → clear error. |
| `shared/uploads.py`, `shared/blobstore.py` | Begin → presigned B2 PUT → confirm; SHA-256 dedup (`duplicate`, `unchanged`), new version on the same path, job row + worker wake. Few Neon round trips (pipelined transaction, single-statement confirm). |
| `shared/db.py` | Small `psycopg_pool` per process; idle-only connection check; pipelined transactions; autocommit single statements (PgBouncer-safe). |
| `api/uploads_api.py`, `api/files_api.py` | `POST /v1/uploads`, `POST /v1/uploads/{doc_id}/{version}/confirm`, `DELETE /v1/files/{doc_id}`, `POST /v1/files/{doc_id}/restore` — bearer token, allowlist, `write` scope. |
| `api/file_tools.py` | MCP tools `list_files`, `find_files`, `get_file` (`read`); `upload_file` (base64, 10 MB), `delete_file`, `restore_file` (`write`). |
| `api/upload_page.py`, `api/static/upload/` | `/upload` page: AuthKit sign-in (code + PKCE, CIMD client, server-side code exchange), browser SHA-256, presigned PUT with retries, strict CSP, `textContent` only. |
| `workers/stage1.py`, `workers/jobs.py`, `workers/app.py` | Stage 1: magic-byte sniffing, PDF/OOXML/OLE/text metadata, language, OCR/encryption flags, re-hash check. Neon job queue (`SKIP LOCKED`, 10-min lease, retry with backoff); claims on every boot and on `POST /internal/jobs/wake`. |
| `tests/samples.py`, `tests/exit/test_phase_3.py` | 20 generated mixed files; automated exit test (D-031). |
| `docs/runbooks/phase-3-setup.md` | B2 CORS (CLI), WorkOS (nothing needed), sample files, GitHub `dev` secrets. |

## How to verify

1. Actions → **exit-tests** → Run workflow: 12 tests (Phases 0–3) pass, none skipped; the log
   prints the Neon round trip, API seconds per file and B2 PUT seconds.
2. Open `https://deephold-api-dev.onrender.com/upload`, sign in, upload a file; then from an agent:
   `find_files` with a misspelled name and `get_file` on the result (status `metadata_extracted`).

## Results

| Check | Result |
| --- | --- |
| CI (lint, format, mypy strict, 170 unit tests) | Pass |
| Exit tests ×3 from `phase-3` (Phases 0–3, 12 tests) | Pass — 46632706657, 46632955413, 46633208382 |
| Exit tests on `main` after merge (`07ec953`) | Pass — 46653313692, 46655187859 |
| API time per upload (begin + confirm), 20 files | max 0.68 s (63 ms to Neon), 0.10 s (6 ms) — limit 1 s (D-032) |
| B2 PUT per file (reported, not gated) | max 2.4 s in the final runs; spikes to 6.6 s and B2 500s seen earlier, now retried |
| Stage 1 on 20 mixed files | all `metadata_extracted` with the expected MIME type and metadata |
| Upload page (user, live) | AuthKit sign-in → presigned PUT → confirm → stage 1 (`/connect-agents.md`) |

### Agent part (MCP, 2026-12-01, allowlisted writer from Claude Code)

| Step | Result |
| --- | --- |
| `upload_file` ×3 to `/_exit/phase3-agent/` | `confirmed`, status `uploaded` |
| `list_files(scope.paths=["/_exit/phase3-agent/*"])` | 3 cards, all `metadata_extracted` within ~1.5 s of upload |
| `find_files("q3 vender invoise sumary")` (fuzzy, no scope) | top hit `Q3_Vendor_Invoice_Summary.txt`, score 0.55 |
| `get_file(d_d2a9eec0fc3d840a)` | card + version: `text/markdown`, sha256, `file_meta` {kind text, language en, 75 lines} |
| `delete_file` ×3 (clean-up) | `deleted: true` |

## Gate review (2026-12-01)

**T3 verification + security review** (fresh agent, read-only, `07ec953`): lint, format, mypy
strict and 170 unit tests pass; every checklist item built, nothing from a later phase. Verified
sound: `write` scope + allowlist on every write path; upload page PKCE/state/server-side exchange,
CSP, `textContent` only; B2 keys built from doc id + version + sanitised name (no traversal);
all SQL values bound; concurrent begin on one path serialised; confirm atomic and idempotent;
constant-time internal token check; no document text or secrets in logs. Verdict: pass with
follow-ups. Findings, fixed on `phase-4` before Phase 4 work (174 unit tests pass):
- **Important** — any anonymous POST body was buffered whole before the 401 (FastAPI reads the
  body before dependencies); `/mcp` had no body cap for allowlisted readers. Now
  `api/body_limit.py`: 413 by `Content-Length` or while streaming; 64 KB default, `/mcp` sized
  for one 10 MB base64 `upload_file`.
- **Important** — a `failed` latest version made re-uploading the same bytes return `unchanged`
  forever. A failed version is no longer "unchanged".
- **Important** — dedup could reuse a version still `uploaded` (bytes not yet hash-checked), so
  wrong bytes declared under someone else's hash could poison later uploads. Only
  stage-1-checked versions are reused now (exit test: dedup check moved after stage 1).
- **Important** — a job that crashed or hung the worker was re-claimed every 10 min forever (the
  lease-expiry path ignored `max_attempts`). Exhausted expired leases now fail the job and the
  version; the OLE check reads at most 4 MB instead of the whole file.
- **Minor, fixed** — job/version writes now require the worker to still hold the lease (and the
  version to still be `uploaded`); transient errors store only the exception type.
- **Minor, carried to Phase 4** — a presigned PUT URL stays valid 15 min after confirm, so bytes
  could be replaced after stage 1's hash check: stage 2 re-checks the hash before parsing.
  Per-file time caps on extraction arrive with the Phase 4 parser caps.
- **Accepted** — regex validated with Python `re` but run by Postgres: errors are caught and the
  5 s statement timeout bounds cost.

- **What we learned:** latency from Neon round trips, not query time, dominated uploads (~18 →
  ~5 trips per upload); B2 adds 0.2–6 s per small PUT and occasional 500s that must be retried;
  a free Render worker can miss a wake call while asleep, so it claims queued jobs on every boot.
- **Free-tier usage:** B2 — ~150 small objects from exit-test runs (KBs). Neon — well inside
  compute hours. Render — build minutes and short awake periods. No Voyage/Groq calls added.
- **Decisions:** D-026–D-032 (upload design, soft delete, exit test), D-033 (no scheduled sweep yet).
- **Risks / carried forward:**
  - No raw-file download or content read yet: `read` is Phase 4.
  - Unconfirmed `pending_upload` versions and their B2 objects are never cleaned up (parked).
  - Exit-test runs leave soft-deleted rows and bytes under `/_exit/` (parked: hard purge).
  - `find_files` fuzzy scores every row; add the trigram index path before the catalog grows.
  - The MCP client may cache the old server description ("only `ping`"); reconnect to refresh.
  - User sample documents (20+ real files) still to provide — needed for Phase 4 parser quality.
- **Gate decisions:** scheduled job sweep → not now (D-033).
- **Go / reorder / stop for Phase 4:** **go** — approved by the user 2026-12-01 (D-034).
