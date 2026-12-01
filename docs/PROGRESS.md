# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 1 — Connectivity verification (Phase 0 done, D-016)
- **Status:** Phase 1 deployed; `/health/deep` green on API and worker, 3 runs in a row
- **Blocked on:** nothing
- **Next:** independent verification + security review → Phase 1 gate review

## Phase 1 checklist

- [x] `/health/deep` on API: B2, Neon, Qdrant (dense + BM25 hybrid), API → worker round trip (D-017; least privilege D-018)
- [x] Worker `/health/deep`: B2, Neon, Qdrant, Voyage, Groq; plus `/internal/roundtrip`
- [x] Alembic with empty baseline `0001`; worker runs `alembic upgrade head` on start
- [x] JSON logs with `request_id`, forwarded API → worker via `X-Request-ID`
- [x] Unit tests (no network) and `tests/exit/test_phase_1.py`; exit-tests also daily
- [x] [USER] `INTERNAL_API_TOKEN` + service keys in Render and GitHub `dev` (`docs/runbooks/phase-1-setup.md`)
- [x] Merged (`0ccaaca`), deployed; exit tests (Phase 0 + 1) green 3 runs in a row: 46590374075, 46590491957, 46590575794
- [ ] Independent verification (T2) → gate review in `docs/phases/phase-1.md`

Phase 0: done and approved (D-016); report in `docs/phases/phase-0.md`.

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. ~7 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
