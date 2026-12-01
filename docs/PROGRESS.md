# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 2 — MCP server and agent auth (Phases 0–1 done, D-016, D-019)
- **Status:** Phase 1 complete; `/health/deep` green on API and worker; security review fixes deployed
- **Blocked on:** nothing
- **Next:** user approves the Phase 1 gate (`docs/phases/phase-1.md`) → Phase 2 (MCP + auth)

## Phase 1 checklist

- [x] `/health/deep` on API: B2, Neon, Qdrant (dense + BM25 hybrid), API → worker round trip (D-017; least privilege D-018)
- [x] Worker `/health/deep`: B2, Neon, Qdrant, Voyage, Groq; plus `/internal/roundtrip`
- [x] Alembic with empty baseline `0001`; worker runs `alembic upgrade head` on start
- [x] JSON logs with `request_id`, forwarded API → worker via `X-Request-ID`
- [x] Unit tests (no network) and `tests/exit/test_phase_1.py`; exit-tests also daily
- [x] [USER] `INTERNAL_API_TOKEN` + service keys in Render and GitHub `dev` (`docs/runbooks/phase-1-setup.md`)
- [x] Deployed (`8df8bf6`); exit tests (Phase 0 + 1) green 3 runs in a row: 46591308070, 46591406641, 46591490083
- [x] Independent verification + T3 security review; findings fixed; gate review in `docs/phases/phase-1.md`
- [x] [USER] Phase 1 gate approved (D-019)

Phase 0: done and approved (D-016); report in `docs/phases/phase-0.md`.

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. ~7 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
