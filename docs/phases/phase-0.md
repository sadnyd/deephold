# Phase 0 — Accounts, repository and deployment pipeline

**Status:** deployed to Render (dev) · exit test 3/3 green · remaining accounts pending · gate not yet reviewed

## Goal

Every service account exists, secrets are stored safely, and a push to GitHub deploys the API and
the worker to Render — with nothing running on a laptop.

## What was built

| Path | What it is |
| --- | --- |
| `api/main.py` | FastAPI app; `GET /health` returns status, env, version, commit. No external calls. |
| `shared/config.py` | Typed settings from env vars (`APP_ENV`, `GIT_SHA`, `LOG_LEVEL`). |
| `workers/app.py` | Worker service (FastAPI); `GET /health` returns status, env, version, commit. |
| `render.yaml` | Render Blueprint: free web services `deephold-api-dev` and `deephold-worker-dev` (Virginia); `uv sync` runtime deps; `GIT_SHA` from `RENDER_GIT_COMMIT`. |
| `.github/workflows/ci.yml` | Lint, format, types, unit tests, worker import check. Reused by deploys. |
| `.github/workflows/deploy-api.yml` | After CI: call the Render deploy hook for this commit (dev on push, prod manual) → wait until `/health` reports the commit. |
| `.github/workflows/deploy-workers.yml` | Same as deploy-api for `deephold-worker-dev`. |
| `.github/workflows/exit-tests.yml` | Runs `tests/exit` after deploys; fails if any test is skipped. |
| `.devcontainer/` | Codespaces environment for editing in the browser. |
| `tests/unit/` | `/health` and config tests. |
| `tests/exit/test_phase_0.py` | Live checks: API `/health`, worker `/health`. |

## How it fits the architecture

Only the two compute pieces exist so far: the Render API service (empty except `/health`) and the
Render worker service (empty except `/health`). Phase 1 connects them to B2, Neon, Qdrant, Voyage and Groq.

## How to verify

1. Complete `docs/runbooks/phase-0-setup.md`.
2. Push to `main`; both deploy workflows go green, including their smoke steps.
3. Run **exit-tests**: 2 passed, 0 skipped. Repeat 3 times.

## Exit test

`GET /health` returns `ok` from the public API URL, and the worker's `/health` returns `ok` from its public URL.

## Results

| Check | Where | Result |
| --- | --- | --- |
| ruff, format, mypy | Agent workspace | Pass |
| Unit tests (5) | GitHub Actions CI | Pass |
| Runtime-only install + start command | Render build | Pass |
| API deploy (Render) + `/health` | Cloud | Pass — deploy-api run 46570937463 (attempt 2) |
| Worker deploy (Render) + `/health` | Cloud | Pass — deploy-workers run 46570937499 |
| Exit tests ×3, no skips | Cloud | Pass — 2 run, 0 skipped, three runs in a row |

## Gate review (fill in when the exit test passes)

- What we learned:
- Free-tier usage so far:
- Decisions made (link `DECISIONS.md` ids):
- Go / reorder / stop for Phase 1:
