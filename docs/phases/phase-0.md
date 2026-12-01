# Phase 0 — Accounts, repository and deployment pipeline

**Status:** code complete · cloud setup pending (user) · gate not yet reviewed

## Goal

Every service account exists, secrets are stored safely, and a push to GitHub deploys the API to
Cloud Run and the workers to Modal — with nothing running on a laptop.

## What was built

| Path | What it is |
| --- | --- |
| `api/main.py` | FastAPI app; `GET /health` returns status, env, version, commit. No external calls. |
| `shared/config.py` | Typed settings from env vars (`APP_ENV`, `GIT_SHA`, `LOG_LEVEL`). |
| `workers/app.py` | Modal app `deephold-workers`; `ping()` returns a fixed payload. |
| `Dockerfile` | Python 3.12 slim + uv; runtime deps only; non-root; honours Cloud Run `PORT`. |
| `.github/workflows/ci.yml` | Lint, format, types, unit tests, worker import check. Reused by deploys. |
| `.github/workflows/deploy-api.yml` | Build → push to Artifact Registry → deploy `api-dev` (push) or `api` (manual) → curl `/health`. |
| `.github/workflows/deploy-workers.yml` | `modal deploy --env dev` (push) or `main` (manual) → call `ping`. |
| `.github/workflows/exit-tests.yml` | Runs `tests/exit` after deploys; fails if any test is skipped. |
| `.devcontainer/` | Codespaces environment for editing in the browser. |
| `tests/unit/` | `/health` and config tests. |
| `tests/exit/test_phase_0.py` | Live checks: Cloud Run `/health`, Modal `ping`. |

## How it fits the architecture

Only the two compute pieces exist so far: the Cloud Run service (empty except `/health`) and the
Modal app (one function). Phase 1 connects them to R2, Neon, Qdrant, Voyage and Groq.

## How to verify

1. Complete `docs/runbooks/phase-0-setup.md`.
2. Push to `main`; both deploy workflows go green, including their smoke steps.
3. Run **exit-tests**: 2 passed, 0 skipped. Repeat 3 times.

## Exit test

`GET /health` returns `ok` from the public Cloud Run URL, and the deployed Modal `ping` answers.

## Results

| Check | Where | Result |
| --- | --- | --- |
| ruff, format, mypy | Agent workspace | Pass |
| Unit tests (4) | Agent workspace | Pass |
| Runtime-only install + start command | Agent workspace (simulated image) | Pass |
| Docker image build | GitHub Actions | Pending first push |
| Cloud Run deploy + `/health` | Cloud | Pending user setup |
| Modal deploy + `ping` | Cloud | Pending user setup |
| Exit tests ×3, no skips | Cloud | Pending |

## Gate review (fill in when the exit test passes)

- What we learned:
- Free-tier usage so far:
- Decisions made (link `DECISIONS.md` ids):
- Go / reorder / stop for Phase 1:
