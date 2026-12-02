# Deephold

Upload files once; any agent harness (Claude Code, Codex, Copilot, Cursor) finds and reads them —
down to the page and paragraph — through one MCP server. Cloud only, built on free tiers.

**Status:** Phase 5 of 10 (chunk, index and search) built and deployed to dev; up to 10 users with
private workspaces (D-043). See [`docs/PROGRESS.md`](docs/PROGRESS.md).

**Stack:** FastAPI + official MCP Python SDK on Render (API and worker), Backblaze B2, Neon
Postgres, Qdrant Cloud, WorkOS AuthKit, Voyage AI, Xberg + LlamaParse, a static web app on Vercel.
Details and alternatives: [`docs/architecture.md`](docs/architecture.md).

## Start here

| If you want to… | Read |
| --- | --- |
| Understand what we are building | [`docs/design.md`](docs/design.md) |
| See which cloud services run it and why | [`docs/architecture.md`](docs/architecture.md) |
| See the build order and exit tests | [`docs/plan.md`](docs/plan.md) |
| Know where things stand right now | [`docs/PROGRESS.md`](docs/PROGRESS.md) |
| Connect an agent (Claude Code, Codex, Cursor, VS Code) | [`docs/guides/connect-agents.md`](docs/guides/connect-agents.md) |
| Add, remove or approve users | [`docs/runbooks/manage-users.md`](docs/runbooks/manage-users.md) |
| Do setup tasks (accounts, keys), phase by phase | [`docs/runbooks/`](docs/runbooks/) |
| Work on this repo as a coding agent | [`AGENTS.md`](AGENTS.md) |

## Repository layout

```
deephold/
├── AGENTS.md                 Rules for coding agents (all harnesses)
├── CLAUDE.md                 Pointer to AGENTS.md for Claude Code
├── CHANGELOG.md              What each phase added
├── README.md
├── pyproject.toml, uv.lock   Dependencies (uv), lint/type/test config
├── .env.example              Names of every setting; real values live in secret stores
├── api/                      Render web service: upload/files REST API, MCP server, users API
├── render.yaml               Render Blueprint: API and worker services
├── shared/                   Config, models, catalog, search and store clients shared by api/ and workers/
├── workers/                  Render worker service: ingestion stages 1, 2, 4, 5
├── migrations/               Alembic (run by the worker on start)
├── web/                      Static web app (Vercel; also served at /upload by the API)
├── evals/                    Golden questions and recall@k runner
├── scripts/                  users.py — manage users from a terminal
├── tests/
│   ├── unit/                 Fast, no network
│   └── exit/                 One live test per phase (plus 5a), run in CI against dev
├── docs/
│   ├── design.md             High-level design
│   ├── architecture.md       Cloud services and free tiers
│   ├── plan.md               Phases, checklists, exit tests
│   ├── query-catalogue.md    Common company queries vs our tools
│   ├── PROGRESS.md           Current state (kept short)
│   ├── DECISIONS.md          Decision log
│   ├── phases/               One report per phase (built, verified, gate review)
│   ├── runbooks/             Step-by-step tasks for the user
│   ├── guides/               Connecting agents
│   └── img/                  Diagrams
├── .github/
│   ├── workflows/            ci, deploy-api, deploy-workers, exit-tests, manage-users
│   └── copilot-instructions.md
└── .devcontainer/            Codespaces (edit in the browser)
```

`tests/integration/` is created when a phase needs it.

## Working on it (no local installs)

1. Open the GitHub repo → **Code → Codespaces → Create codespace**. Dependencies install automatically.
2. Make changes; run `uv run ruff check . && uv run mypy && uv run pytest`.
3. Open a PR; merging to `main` runs CI, deploys the API (`deephold-api-dev`) and worker (`deephold-worker-dev`) to Render, then runs the exit tests (also daily).
4. Promote to prod by running **deploy-api** / **deploy-workers** manually with target `prod` (prod services are added before the first promotion).

## Documentation rule

At the end of every phase: update `PROGRESS.md`, add `docs/phases/phase-N.md`, add a `CHANGELOG.md`
section, log gate decisions in `DECISIONS.md`, and update `design.md` / `architecture.md` / `plan.md`
wherever the build differed from the plan.
