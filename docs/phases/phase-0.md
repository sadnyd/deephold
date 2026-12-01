# Phase 0 — Accounts, repository and deployment pipeline

**Status:** deployed to Render (dev) · exit test 3/3 green · remaining accounts pending · gate review written, awaiting approval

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

## Gate review (2026-12-01)

**Independent verification** (fresh agent, T2): no failures. Exit test re-run 46582683826 green
(2 run, 0 skipped) after three green runs in a row; both `/health` endpoints live on commit `5f87cbe`;
CI and both deploys green; no secrets in git history; no workflow bugs. Doc findings fixed
(plan.md checkboxes, D-004 note).

- **What we learned:**
  - "Free tier" often means "card required": Google Cloud (prepayment), Cloudflare R2, Modal
    ($30 needs a card), Koyeb, Northflank and Hugging Face Docker Spaces were ruled out for that reason.
    Every service we use was confirmed card-free at signup.
  - The original stack lost Cloud Run, R2 and Modal; Render (API + worker), Backblaze B2 and US East
    replaced them without changing the design's tools or data model.
  - Neon names its default branch `production`, not `main`.
- **Free-tier usage so far:** Render — a few build minutes and minutes of awake time (of 750 h/month);
  GitHub Actions — roughly 20 short runs, well inside the free minutes; B2, Neon, Qdrant, WorkOS,
  Voyage, Groq — nothing consumed yet.
- **Decisions made:** D-003 (superseded), D-006/D-010 (superseded), D-011 B2, D-012 US East,
  D-013 Render for the API, D-014 Xberg + LlamaParse parsing on Render, D-015 drop Modal; worker is a
  second Render service. Still open: D-005 (Phase 2 gate), D-008, D-009.
- **Risks carried into Phase 1+:**
  - Render free services sleep after 15 idle minutes; a cold start of up to ~1 min may exceed some
    harness tool timeouts (test in Phase 2).
  - Qdrant suspends free clusters after about a week unused; Phase 1's health check should run on a
    GitHub Actions schedule to keep it active.
  - Voyage without a payment method has very low rate limits; revisit before Phase 5 embedding.
  - LlamaParse card requirement unverified (Phase 4). Render 0.1 CPU / 512 MB limits parsing (D-014).
  - Prod Render services not created yet; add before the first promotion.
- **Go / reorder / stop for Phase 1:** agent recommends **go**. Awaiting user approval.
