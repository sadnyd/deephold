# Phase 1 — Connectivity verification

**Status:** deployed (dev, `8df8bf6`) · exit tests 3/3 green · independent verification + security review done · gate review awaiting approval

## Goal

Prove every service works end to end from the running system, before any feature depends on it.

## What was built

| Path | What it is |
| --- | --- |
| `shared/health.py` | One real round trip each: B2 put/get/delete (exact version), Neon `SELECT 1` + temp scratch table + Alembic revision, Qdrant throwaway `dev_health_*` collection with dense + server-side BM25, RRF hybrid query, delete; Voyage embed; Groq JSON completion. Parallel, timed, cleanup logged, errors scrubbed of secrets, missing settings named. |
| `shared/deep.py` | Builds the `/health/deep` response (200 all ok / 503 otherwise). |
| `shared/auth.py` | Shared-token check (`INTERNAL_API_TOKEN`): byte comparison, timing-safe, fails closed. |
| `shared/logs.py` | JSON log lines with `request_id`; `X-Request-ID` validated, echoed and forwarded. |
| `api/main.py` | `/health/deep`: B2, Neon, Qdrant + API → worker round trip (D-018). |
| `workers/app.py` | `/health/deep`: B2, Neon, Qdrant, Voyage, Groq; `POST /internal/roundtrip` (B2 + Neon). |
| `alembic.ini`, `migrations/` | Alembic, empty baseline `0001`; worker runs `upgrade head` on start. |
| `render.yaml` | Secret names declared `sync: false`; `WORKER_BASE_URL`; least-privilege keys per service. |
| `tests/unit/` | Auth (401/503, non-ASCII header), missing-config naming, scrubbing, request_id, round-trip logic, logs. |
| `tests/exit/test_phase_1.py` | Live `/health/deep` on API and worker, exact check sets, request_id echoed. |
| `.github/workflows/exit-tests.yml` | Token wired in; daily schedule. |

## How to verify

1. Actions → **exit-tests** → Run workflow. Expect "exit tests: 4 run, 0 skipped".
2. Without the token, `/health/deep` on either service returns 401.

## Results

| Check | Result |
| --- | --- |
| CI (lint, mypy strict, unit tests) | Pass |
| Deploys (API, worker) | Pass |
| Exit tests ×3 (Phase 0 + 1) | Pass — 46591308070, 46591406641, 46591490083 |
| Unauthenticated `/health/deep`, `/internal/roundtrip` | 401 on both services |
| Qdrant server-side BM25 (Cloud Inference) on free cluster | Works |

## Gate review (2026-12-01)

**Independent verification + security review** (fresh agent, T3): exit tests green, auth enforced
live, plan fully covered, no secrets in git. Findings, all fixed and re-verified: non-ASCII
`Authorization` header gave 500 (now 401, checked live); a malformed `DATABASE_URL` could leak its
password in an error (password and any `postgres://` URL now scrubbed); API declared unused
Voyage/Groq keys (removed); cleanup could leave a Qdrant collection or mask errors (fixed); Alembic
had no connect timeout (10 s). Added the missing tests it named.

- **What we learned:** the free Qdrant cluster supports server-side BM25, so no local sparse
  encoder is needed. Least privilege (D-018) caught a doc/key mismatch early. GitHub PR merges add a
  merge commit to `main`; merges from here use merge commits too, no force-push.
- **Free-tier usage:** per run 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), a few
  B2/Neon/Qdrant operations; ~10 runs so far plus one daily. Negligible against all limits.
- **Decisions:** D-017 (health design, shared token, daily run), D-018 (least privilege).
- **Risks / carried forward:**
  - `/health/deep` has no rate limit; token-gated only. Fine for dev; revisit before prod.
  - Worker start continues if Alembic fails (shown in `/health/deep`). From Phase 3, when tables
    exist, decide whether a failed migration should stop the worker.
  - Render cold start (~1 min) vs harness tool timeouts — test in Phase 2.
  - Voyage low rate limit without a payment method — revisit before Phase 5.
- **Phase 2 gate decisions coming up:** which harnesses first; query-catalogue additions (D-005).
- **Go / reorder / stop for Phase 2:** agent recommends **go**. Awaiting user approval.
