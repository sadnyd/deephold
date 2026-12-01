# Changelog

One section per phase. Newest first.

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
