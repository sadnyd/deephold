# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 3 — store and find files (Phases 0–2 done, D-016, D-019, D-025)
- **Status:** Phase 3 not started; Phase 2 approved (report: `docs/phases/phase-2.md`)
- **Blocked on:** nothing
- **Next:** load Phase 3 in `plan.md`, make the task list, surface [USER] tasks (sample documents)

Phases 0–2: done and approved (D-016, D-019, D-025); reports in `docs/phases/`.

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- User access control: 50-user cap + admin endpoint to toggle access (D-024) — Phase 9; admin UI after that. Until then, access stays the `render.yaml` allowlist (D-021).
- Query-catalogue: numeric scope filters (Phase 6/8) and department/owner (Phase 6) accepted (D-023); email, HTML/VTT/SRT, images not now.

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. ~7 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
