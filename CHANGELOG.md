# Changelog

One section per phase. Newest first.

## Unreleased — multiple users, private workspaces (D-043)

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

## Unreleased — hosted web app (D-035)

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
