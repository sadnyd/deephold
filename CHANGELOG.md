# Changelog

One section per phase. Newest first.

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
