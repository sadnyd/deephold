# Changelog

One section per phase. Newest first.

## Phase 0 — 2026-12-01 (code complete, awaiting cloud setup)

**Added**
- Project scaffold: single repo, `uv` lockfile, ruff, mypy (strict on `api/` and `shared/`), pytest.
- `api/`: FastAPI app with `GET /health`; Dockerfile for Cloud Run (runtime deps only, non-root user).
- `workers/`: Modal app `deephold-workers` with a `ping` function.
- GitHub Actions: `ci`, `deploy-api` (Artifact Registry + Cloud Run, Workload Identity Federation), `deploy-workers` (Modal), `exit-tests`.
- Codespaces devcontainer.
- Docs: design, architecture, plan, query catalogue, Phase 0 runbook, progress, decisions, AGENTS.md.

**Verified in the agent workspace**
- Lint, format, type checks, 4 unit tests pass.
- Runtime-only install (as in the image) starts and serves `/health`.
- Exit tests skip cleanly without cloud credentials (they must not skip in CI).
