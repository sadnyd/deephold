# Decisions log

Append-only. One entry per decision: id, date, decision, reason, status. Gate decisions go here.

| ID | Date | Decision | Reason | Status |
| --- | --- | --- | --- | --- |
| D-001 | 2026-12-01 | Stack: R2, Neon, Qdrant Cloud, Modal, Cloud Run, WorkOS AuthKit, Voyage, Groq, LlamaParse (optional) | Free tiers, cloud only, compatible platforms (`architecture.md`) | Accepted |
| D-002 | 2026-12-01 | Fiscal year April–March is the workspace default for period tags | User decision in design review | Accepted |
| D-003 | — | Region for every service | Must be one geography to keep latency low | **Open — user, Phase 0** |
| D-004 | 2026-12-01 | Single repo, single folder; `uv` with lockfile; app (not library) layout | Manageability; reproducible builds in CI and Cloud Run | Accepted |
| D-005 | — | Accept query-catalogue additions into the plan (email, HTML, VTT/SRT, images, numeric scope filters, department field) | Found while simulating common queries (`query-catalogue.md`) | **Open — Phase 2 gate** |
| D-006 | 2026-12-01 | GitHub → GCP auth via Workload Identity Federation; no JSON keys | No long-lived credentials in GitHub | Accepted |
| D-007 | 2026-12-01 | Push to `main` deploys **dev** only; prod is a manual workflow run | Agents work on dev; user promotes | Accepted |
| D-008 | — | Contradiction flagging between files: in the layer or left to agents | Carried from design | Open |
| D-009 | — | Permissions per file only, or down to sections | Carried from design | Open |
