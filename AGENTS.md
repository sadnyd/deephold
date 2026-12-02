# AGENTS.md — Deephold

Instructions for any coding agent (Claude Code, Codex, Copilot, Cursor) working in this repo.
Read this file first, every session. Keep it under ~300 lines; move detail into `docs/`.

---

## 1. What we are building

An LLM-agnostic data layer: users upload files once, an async pipeline parses, tags, chunks and
indexes them, and any agent harness reaches them through one MCP server with precise tools
(file listing, fuzzy filename search, tags, BM25, dense/sparse/hybrid search, exact `read` by locator).

**Sources of truth (read the relevant section, not the whole doc):**

| Doc | Use it for |
| --- | --- |
| `docs/design.md` — High-Level Design | Data model, locators, metadata rules, the MCP tools (17 since D-042), write-back limits |
| `docs/architecture.md` — Cloud Architecture | Which service does what, free-tier limits, compatibility rules |
| `docs/plan.md` — Phased Implementation Plan | Phase scope, checklists, exit tests, gates |
| `docs/PROGRESS.md` | Current phase, what is done, what is blocked (agents update this) |
| `docs/DECISIONS.md` | Every decision made at a gate, with date and reason (agents append) |

If code and docs disagree, stop and ask. Do not silently "fix" the design.

## 2. Stack and repo layout

- **Render** (`api/`, free web service from `render.yaml`): FastAPI app serving the upload/files REST API, the MCP server at `/mcp` (official MCP Python SDK, streamable HTTP), `/upload` and `/internal/*` (users, reprocess).
- **Render worker service** (`workers/`, free web service): ingestion stages 1, 2, 4, 5 incl. parsing with Xberg + LlamaParse fallback (D-014); stage 3 tagging (Phase 6) and DuckDB `query_table` (Phase 7) will live here too; woken by the API, claims jobs from Neon (D-015). Scheduled jobs: GitHub Actions `schedule`.
- **Vercel** (`web/`, Hobby): static web app, no framework, no dependencies (D-035).
- **Backblaze B2**: `raw/` and `parsed/` objects (S3 API via `boto3`; presigned PUT, not POST).
- **Neon Postgres**: catalog, units/blocks, chunks, jobs, users; `pg_trgm` for fuzzy/regex/exact.
- **Qdrant Cloud**: dense (Voyage) + server-side BM25 sparse vectors, payload filters.
- **WorkOS AuthKit**: OAuth authorization server for MCP and the web app; access and workspaces come from the Neon `users` table (D-043).
- **Voyage AI** (`voyage-4-lite` embeddings), **Groq** (tagging LLM, Phase 6; health check only today), **LlamaParse** (parse fallback for scans and hard layouts).

```
api/            FastAPI + MCP server, tool handlers, REST, users API
workers/        Render worker service: stages, parsers, embedders
shared/         Config, Pydantic models (Locator, Scope, Hit), catalog, search, store clients
web/            Static web app (Vercel; same page served at /upload)
tests/          unit/ (no network), exit/ (one file per phase, plus 5a); integration/ when needed
docs/           design, architecture, plan, query-catalogue, PROGRESS, DECISIONS,
                phases/ (reports + designs), runbooks/ (user tasks), guides/, img/
.github/        workflows: ci, deploy-api, deploy-workers, exit-tests, manage-users
.devcontainer/  Codespaces
migrations/     Alembic (worker runs `upgrade head` on start)
evals/          Golden questions, recall@k
scripts/        users.py (manage users via /internal/users)
```

Dependencies are managed with `uv` (`pyproject.toml` + `uv.lock`). Add a runtime dependency only
when the API needs it; worker-only packages go in the `workers` dependency group.

## 3. Non-negotiable rules

1. **Current phase only.** Check `docs/PROGRESS.md`. Do not build features from later phases, even "small" ones. If a later-phase need appears, note it in PROGRESS under *Parked*.
2. **Never break an earlier exit test.** All `tests/exit/` must pass before a phase is called done.
3. **Cloud only.** No local databases, local Qdrant, or Docker services. Code runs in CI, Render, or a Codespace. Integration tests hit the **dev** resources (see §9).
4. **No secrets in code, logs, prompts or commits.** Read them from environment variables (Render, GitHub secrets). Never echo a key, even partially.
5. **Additive changes.** New tables, columns, tools and stages are fine. Renaming or reshaping existing ones needs a migration plan in `DECISIONS.md` and user approval.
6. **Destructive actions need the user.** Dropping tables, deleting buckets/collections, force-pushing, rotating keys, changing billing: propose, then wait.
7. **Protect free-tier quotas.** Tests use recorded fixtures for Voyage and Groq by default. Live calls only in `integration/` and `exit/`, marked and counted.
8. **Two failed attempts → stop and report.** Do not loop. Summarise what was tried, the error, and your best hypothesis.

## 4. Task tiers — pick the cheapest model that can do the job

Classify every task **before** starting it. Put the tier in the task list. Use the model family your
harness offers; Claude examples shown.

| Tier | Model class | Use for | Examples in this repo |
| --- | --- | --- | --- |
| **T1 — Simple** | Small/fast (e.g. Claude Haiku) | Clear spec, 1–2 files, no design choices, easy to verify | Config and env wiring, boilerplate endpoints, Pydantic models from a given schema, docstrings, README/runbook edits, lint/type fixes, test fixtures, renaming, GitHub Actions YAML tweaks, updating PROGRESS.md |
| **T2 — Standard** | Mid (e.g. Claude Sonnet) | Feature work inside one module following existing patterns | A new MCP tool modelled on an existing one, an Alembic migration, a pipeline stage, B2/Neon/Qdrant client code, unit + integration tests, the upload page, DuckDB query guardrails |
| **T3 — Complex** | Top (e.g. Claude Opus) | Cross-service design, correctness-critical, or ambiguous | Schema and locator design, hybrid search + RRF + scope pre-filtering, auth/OAuth and permission filters, tagging reconciliation logic, write-back evidence checks, debugging failures that span API ↔ workers ↔ stores, eval analysis and retrieval tuning, phase gate reviews |

**Routing rules**

- Default to T2. Drop to T1 when the task is mechanical; raise to T3 when it touches auth, data model, ranking, or more than one service.
- A T3 agent should **plan and delegate**: write the design/spec, then hand T1/T2 pieces to cheaper subagents with exact file paths and acceptance checks.
- **Escalate** a T1/T2 task when: the spec is ambiguous, a test fails for a non-obvious reason, or the change grows past ~3 files. Report up; do not guess.
- **Reviews:** security, auth and data-model changes get a T3 review by a fresh agent that did not write the code.

## 5. Subagents and parallel work

Spawn subagents to **save context and time**, not by habit. Each spawn starts cold and re-reads files, so it has a cost.

**Spawn a subagent when**
- The task is independent and well-specified (inputs, files, done-check are clear).
- It is read-heavy exploration whose details you don't need (e.g. "find every place Scope is built and report file:line").
- Several independent pieces can run at once (see the map below).
- You need an independent verifier for an exit test or a security-sensitive change.

**Do NOT spawn when**
- The task is small (< ~15 minutes or 1–2 files) — just do it.
- Steps depend on each other's output, or touch the **same files** (merge conflicts, wasted tokens).
- The work needs the full conversation context or an unresolved design decision.
- You'd only be passing the work back and forth.

**How to brief a subagent**
- Self-contained prompt: goal, exact files/dirs, interfaces to respect, the done-check, the tier.
- Ask for a **short result**: what changed (paths), test results, open issues. No file dumps.
- One integrator (the parent) merges, runs the full test suite, and updates PROGRESS.md.
- Never let two subagents edit the same file in parallel.

**Parallelism map by phase** (`‖` = can run in parallel, `→` = must follow)

| Phase | Parallel tracks |
| --- | --- |
| 0 | Repo scaffold + CI (T1) ‖ deploy workflows (T1) → placeholder `/health` deploy (T1) |
| 1 | One health check per service: B2 ‖ Neon ‖ Qdrant ‖ Voyage ‖ Groq (T1 each) → API → worker round-trip (T2) → `/health/deep` aggregation (T1) |
| 2 | MCP server mount (T2) ‖ AuthKit token verification (T3) → `ping` tool (T1) → harness connection guides (T1) |
| 3 | Catalog schema + migration (T2) → { upload API (T2) ‖ stage 1 worker (T2) ‖ `find_files` with pg_trgm (T2) } → upload page (T1) |
| 4 | Xberg parser on Render (T2) ‖ LlamaParse fallback (T2) → locator + blocks storage (T3) → `read` + outline (T2) |
| 5 | Chunker (T2) ‖ Qdrant collection + payload indexes (T2) → search + RRF + pre-filters (T3) ‖ golden set authoring (user + T1) |
| 6 | Deterministic rules (T2) ‖ Groq tagger + rate limiter (T2) → reconciliation (T3) → review page (T1) |
| 7 | Parquet export + `query_table` (T2) ‖ entity normalisation (T2) → link graph + `find_related` (T3) |
| 8 | Field rules + evidence check (T3) → tools + history/revert (T2) → review integration (T1) |
| 9 | Audit log (T2) ‖ observability (T2) ‖ eval CI (T2) ‖ backup job (T1) → isolation tests (T3) |

## 6. Tasks only the user can do

Agents **prepare** these (exact steps, what to paste where), the user **does** them, then the agent
**verifies** them. Flag them at the *start* of a phase so they don't block work later. Mark them
`[USER]` in the task list and in PROGRESS.md.

| Phase | User task | Agent's part |
| --- | --- | --- |
| 0 | Create accounts: Render, Backblaze B2, Neon, Qdrant Cloud, WorkOS, Voyage AI, Groq (LlamaParse in P4) — all without a card | Checklist with links and which plan to pick |
| 0 | Choose regions (one geography for all) | Table of each service's available regions |
| 0 | Create API keys/tokens; paste them into Render environment variables and GitHub Actions secrets | Names of every secret and where each goes; never ask for the value in chat |
| 0 | Create the GitHub repo and grant CI access to Render (deploy hooks) | Workflow files and the exact permissions needed |
| 2 | Configure AuthKit in the WorkOS dashboard (enable dynamic client registration, set redirect/resource URLs) | Values to enter, then a script that checks the metadata endpoints |
| 2 | Sign in from each harness (browser OAuth) and add the MCP server to Claude Code, Codex, etc. | Per-harness connection guide; then confirm `ping` works |
| 3, 5 | Provide real sample documents (20+ mixed files; no client-confidential data on free tiers) | List of file types and cases needed |
| 5 | Write or approve the golden questions and their expected answers | Draft questions from the sample docs for approval |
| 6 | Approve the seed taxonomy; do the 30-file tag spot-check; work the review queue | Draft taxonomy; spot-check sheet; review page |
| Every gate | Approve "continue / reorder / stop" and the gate decisions in plan.md | Gate summary: exit-test results, quota usage, open risks |
| Any | Anything involving payment, plan upgrades, deleting cloud resources, or rotating keys | Proposal with impact; then wait |

Agents must never create accounts, enter card details, accept terms, or type passwords on the user's behalf.

## 7. Phase workflow (follow every phase)

1. **Load:** read `PROGRESS.md`, then only the current phase in `plan.md` and the design sections it cites.
2. **Plan:** make a task list. Tag each task `T1/T2/T3`, `[USER]` where relevant, and `‖` for parallelisable groups.
3. **Unblock early:** surface all `[USER]` tasks first, with instructions.
4. **Build:** smallest working slice first, then widen. Commit per task with a clear message.
5. **Test:** unit → integration (dev resources) → the phase exit test in `tests/exit/phase_N.py`.
6. **Verify:** a fresh subagent (T2, or T3 for P2/P5/P8/P9) runs all exit tests and reviews the diff against the phase checklist.
7. **Record:** update `PROGRESS.md` (done, parked, quota used); write `docs/phases/phase-N.md` (built, how to verify, results, gate review); add a `CHANGELOG.md` section; append decisions to `DECISIONS.md`; update `design.md`, `architecture.md` or `plan.md` wherever the build differed from them.
8. **Stop at the gate.** Do not start the next phase until the user approves.

**Definition of done for a phase:** checklist complete · exit test passes in the cloud 3 runs in a row · all earlier exit tests pass · docs updated · no secrets in the diff · free-tier usage noted.

## 8. Token economy

- Read the smallest thing that answers the question: `grep`/search first, then the specific function, not whole files or whole docs.
- Never paste full logs, large JSON, or parsed documents into context. Tail, filter, or summarise.
- Prefer targeted edits (diffs) over rewriting files.
- Keep `PROGRESS.md` short (current state, not history); history goes in git and `DECISIONS.md`.
- Reuse test output already in context instead of re-running unchanged tests.
- When handing off between sessions, write a 5-line status in `PROGRESS.md` rather than relying on chat history.
- Don't re-read this file mid-session unless it changed.

## 9. Environments and data

- **dev** and **prod** are separate: Neon branch `dev` vs `production`; Qdrant collection prefix `dev_` vs `prod_`; B2 prefix `dev/` vs `prod/`; Render services `deephold-api-dev` / `deephold-worker-dev` vs `deephold-api` / `deephold-worker` (prod added later).
- Agents work against **dev only**. Promotion to prod is a CI job the user triggers.
- Free tiers (Groq, Voyage, LlamaParse) may retain or train on inputs depending on the provider. Use only non-confidential sample documents until a paid, no-training tier is in place.

## 10. Coding conventions

- Python 3.12, `uv` for dependencies, `ruff` (lint + format), `mypy --strict` on `shared/`, `api/` and `workers/`, `pytest`.
- Pydantic models in `shared/` are the contract for `Locator`, `Scope`, `Hit`, tool inputs/outputs. Change them only with a migration note.
- Every pipeline stage is **idempotent** and keyed by `(doc_id, version, stage)`; safe to retry.
- Every MCP tool: validates input, applies `scope` + permission filters server-side, paginates, enforces a token budget, returns locators.
- Structured JSON logs with `request_id` and `doc_id`; never log document text or secrets.
- Config via environment variables only, loaded once in `shared/config.py`.
- Tests: `tests/unit` (no network), `tests/integration` (dev cloud, marked), `tests/exit` (one per phase).

## 11. Harness setup

- **Claude Code:** add a `CLAUDE.md` containing `@AGENTS.md` so it loads this file.
- **Codex:** reads `AGENTS.md` at the repo root.
- **Copilot / Cursor:** point their repo instructions file at this one (for example, a one-line reference in `.github/copilot-instructions.md`).
- Keep harness-specific files to a single pointer line so there is only one source of truth.
