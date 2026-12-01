# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 0 — Accounts, repository and deployment pipeline
- **Status:** code complete and verified in the agent workspace; waiting on `[USER]` setup
- **Blocked on:** user tasks below (`docs/runbooks/phase-0-setup.md`)
- **Next:** first cloud deploy → run `exit-tests` → Phase 0 gate review

## Phase 0 checklist

- [x] Repo structure, `pyproject.toml`, `uv.lock`, lint/type/test config
- [x] `api/` FastAPI app with `/health`; deployed to Render free web services (`render.yaml`, D-013)
- [x] `workers/` FastAPI worker service with `/health`, deployed to Render (D-015)
- [x] CI workflow; deploy-api (Render deploy hook); deploy-workers (Render deploy hook); exit-tests
- [x] Codespaces devcontainer (cloud editing, no laptop runs)
- [x] Unit tests pass; exit tests written (`tests/exit/test_phase_0.py`)
- [x] [USER] Choose region (runbook step 1) → D-012: US East (no-card stack: D-011, D-013)
- [ ] [USER] Create accounts and resources (step 2)
- [ ] [USER] Secrets and variables in GitHub (step 3)
- [ ] [USER] Push repo to GitHub, first deploy, set `API_BASE_URL_DEV` (step 4)
- [ ] Exit test passes in the cloud 3 runs in a row, no skips
- [ ] Gate review written in `docs/phases/phase-0.md`; user approves Phase 1

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Nothing consumed yet. Phase 0 uses only Render free web service hours (750 h/workspace/month; sleeping services use none).
