# Deephold

Upload files once; any agent harness (Claude Code, Codex, Copilot, Cursor) finds and reads them —
down to the page and paragraph — through one MCP server. Cloud only, built on free tiers.

**Status:** Phase 0 of 10 — see [`docs/PROGRESS.md`](docs/PROGRESS.md).

## Start here

| If you want to… | Read |
| --- | --- |
| Understand what we are building | [`docs/design.md`](docs/design.md) |
| See which cloud services run it and why | [`docs/architecture.md`](docs/architecture.md) |
| See the build order and exit tests | [`docs/plan.md`](docs/plan.md) |
| Know where things stand right now | [`docs/PROGRESS.md`](docs/PROGRESS.md) |
| Do the current phase's setup (accounts, keys) | [`docs/runbooks/phase-0-setup.md`](docs/runbooks/phase-0-setup.md) |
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
├── api/                      Render web service: Upload API, MCP server (Phase 2+)
├── render.yaml               Render Blueprint: API and worker services
├── shared/                   Config and models shared by api/ and workers/
├── workers/                  Render worker service: ingestion stages (Phase 3+)
├── tests/
│   ├── unit/                 Fast, no network
│   └── exit/                 One live test per phase, run in CI against dev
├── docs/
│   ├── design.md             High-level design
│   ├── architecture.md       Cloud services and free tiers
│   ├── plan.md               Phases, checklists, exit tests
│   ├── query-catalogue.md    Common company queries vs our tools
│   ├── PROGRESS.md           Current state (kept short)
│   ├── DECISIONS.md          Decision log
│   ├── phases/               One report per phase (built, verified, gate review)
│   ├── runbooks/             Step-by-step tasks for the user
│   └── img/                  Diagrams
├── .github/
│   ├── workflows/            ci, deploy-api, deploy-workers, exit-tests
│   └── copilot-instructions.md
└── .devcontainer/            Codespaces (edit in the browser)
```

Folders for later phases (`migrations/`, `evals/`, `tests/integration/`) are created in the phase that needs them.

## Working on it (no local installs)

1. Open the GitHub repo → **Code → Codespaces → Create codespace**. Dependencies install automatically.
2. Make changes; run `uv run ruff check . && uv run mypy && uv run pytest`.
3. Push to `main`: CI runs, then dev deploys the API (`deephold-api-dev`) and worker (`deephold-worker-dev`) to Render, then exit tests run.
4. Promote to prod by running **deploy-api** / **deploy-workers** manually with target `prod` (prod services are added before the first promotion).

## Documentation rule

At the end of every phase: update `PROGRESS.md`, add `docs/phases/phase-N.md`, add a `CHANGELOG.md`
section, log gate decisions in `DECISIONS.md`, and update `design.md` / `architecture.md` / `plan.md`
wherever the build differed from the plan.
