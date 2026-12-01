# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 0 — Accounts, repository and deployment pipeline
- **Status:** code complete and verified in the agent workspace; waiting on `[USER]` setup
- **Blocked on:** user tasks below (`docs/runbooks/phase-0-setup.md`)
- **Next:** first cloud deploy → run `exit-tests` → Phase 0 gate review

## Phase 0 checklist

- [x] Repo structure, `pyproject.toml`, `uv.lock`, lint/type/test config
- [x] `api/` FastAPI app with `/health`; Dockerfile (runtime deps only, non-root)
- [x] `workers/` Modal app with `ping`
- [x] CI workflow; deploy-api (Cloud Run via WIF); deploy-workers (Modal); exit-tests
- [x] Codespaces devcontainer (cloud editing, no laptop runs)
- [x] Unit tests pass; exit tests written (`tests/exit/test_phase_0.py`)
- [ ] [USER] Choose region (runbook step 1) → record D-003
- [ ] [USER] Create accounts and resources (step 2)
- [ ] [USER] Workload Identity Federation for GitHub → GCP (step 3)
- [ ] [USER] Secrets and variables in GitHub, Secret Manager, Modal (step 4)
- [ ] [USER] Push repo to GitHub, first deploy, set `API_BASE_URL_DEV` (step 5)
- [ ] Exit test passes in the cloud 3 runs in a row, no skips
- [ ] Gate review written in `docs/phases/phase-0.md`; user approves Phase 1

## Parked (later phases — do not build yet)

- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Nothing consumed yet. Phase 0 uses only Cloud Run (requests), Artifact Registry (one small image) and Modal (one tiny function).
