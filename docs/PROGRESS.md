# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 1 — Connectivity verification (Phase 0 done, D-016)
- **Status:** deploy pipeline live on Render (dev); exit test passed 3 runs in a row (2026-12-01)
- **Blocked on:** nothing; all Phase 0 accounts exist (no card on any)
- **Next:** user approves the Phase 0 gate (`docs/phases/phase-0.md`) → start Phase 1

## Phase 0 checklist

- [x] Repo structure, `pyproject.toml`, `uv.lock`, lint/type/test config
- [x] `api/` FastAPI app with `/health`; deployed to Render free web services (`render.yaml`, D-013)
- [x] `workers/` FastAPI worker service with `/health`, deployed to Render (D-015)
- [x] CI workflow; deploy-api (Render deploy hook); deploy-workers (Render deploy hook); exit-tests
- [x] Codespaces devcontainer (cloud editing, no laptop runs)
- [x] Unit tests pass; exit tests written (`tests/exit/test_phase_0.py`)
- [x] [USER] Choose region (runbook step 1) → D-012: US East (no-card stack: D-011, D-013)
- [x] [USER] Render Blueprint: `deephold-api-dev`, `deephold-worker-dev` live (runbook 2.2–2.3)
- [x] [USER] Backblaze B2: bucket `deephold-storage` (private, US East), endpoint `s3.us-east-005.backblazeb2.com`, key `deephold-dev` (runbook 2.4)
- [x] [USER] Neon: project `empty-dew-37212910`, AWS US East 1; branches `production` (prod) and `dev` (runbook 2.5)
- [x] [USER] Qdrant Cloud: free cluster AWS us-east-1, `https://56f9a7c5-0345-42db-980f-3fbccc77db44.us-east-1-1.aws.cloud.qdrant.io` (runbook 2.6)
- [x] [USER] WorkOS: staging environment, client ID `client_01M8QZJATWJ8W4SY36VKKZVEX4`; AuthKit setup in Phase 2 (runbook 2.7)
- [x] [USER] Voyage AI and Groq API keys created, no payment method (runbook 2.8–2.9)
- [x] [USER] Secrets and variables in GitHub (step 3)
- [x] [USER] First deploy via GitHub Actions → Render (step 4)
- [x] Exit test passes in the cloud 3 runs in a row, no skips (runs 46572550857, 46573302640, 46573380573)
- [x] Independent verification passed; gate review written in `docs/phases/phase-0.md`
- [x] [USER] Phase 0 gate approved (D-016)

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Render: a few build minutes and awake minutes (of 750 h/month). GitHub Actions: ~20 short runs. B2, Neon, Qdrant, WorkOS, Voyage, Groq: nothing consumed yet.
