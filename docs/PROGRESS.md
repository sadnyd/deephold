# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 1 — Connectivity verification (Phase 0 done, D-016)
- **Status:** Phase 1 code on branch `phase-1`, CI green; not deployed yet
- **Blocked on:** `[USER]` token and keys in Render/GitHub (`docs/runbooks/phase-1-setup.md`)
- **Next:** merge `phase-1` → deploy → exit tests ×3 → verification → gate review

## Phase 1 checklist

- [x] `/health/deep` on API: B2, Neon, Qdrant (dense + BM25 hybrid), API → worker round trip (D-017; least privilege D-018)
- [x] Worker `/health/deep`: B2, Neon, Qdrant, Voyage, Groq; plus `/internal/roundtrip`
- [x] Alembic with empty baseline `0001`; worker runs `alembic upgrade head` on start
- [x] JSON logs with `request_id`, forwarded API → worker via `X-Request-ID`
- [x] Unit tests (no network) and `tests/exit/test_phase_1.py`; exit-tests also daily
- [ ] [USER] `INTERNAL_API_TOKEN` + service keys in Render (both) and GitHub `dev` (`docs/runbooks/phase-1-setup.md`)
- [ ] Merge to `main` → deploy → exit tests (Phase 0 + 1) green 3 runs in a row
- [ ] Independent verification (T2) → gate review in `docs/phases/phase-1.md`

Phase 0: done and approved (D-016); report in `docs/phases/phase-0.md`.

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Render: a few build minutes and awake minutes (of 750 h/month). GitHub Actions: ~20 short runs. B2, Neon, Qdrant, WorkOS, Voyage, Groq: nothing consumed yet.
