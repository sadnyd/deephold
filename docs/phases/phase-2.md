# Phase 2 — MCP server and agent auth, end to end

> The `MCP_*_SUBJECTS` allowlist described here was replaced by the Neon `users` table and private
> workspaces in D-043 (`phase-5a-users.md`). This report is kept as the Phase 2 record.

**Status:** deployed (dev, `28337eb`) · exit tests 3/3 green · two agent tools signed in · T3 security review done, findings fixed · gate decisions made (D-022–D-024) · gate approved: go (D-025)

## Goal

Any agent tool can connect to one MCP endpoint, sign in through the browser, and call a tool — and
nobody else can.

## What was built

| Path | What it is |
| --- | --- |
| `api/mcp_server.py` | MCP SDK 2.x `MCPServer`, stateless streamable HTTP (JSON) at `/mcp`; `WorkOSTokenVerifier` (RS256 JWT via AuthKit JWKS: iss, aud = our `/mcp`, exp; agent-identity tokens rejected); subject allowlist; server-side scopes; `ping` tool. |
| `api/main.py` | Mounts the MCP app; lifespan runs its session manager; `/.well-known/oauth-protected-resource` (root alias) and `/.well-known/oauth-authorization-server` (issuer-checked AuthKit metadata); 503 when MCP isn't configured. |
| `shared/config.py` | `AUTHKIT_DOMAIN`, `PUBLIC_BASE_URL`, `MCP_READER_SUBJECTS`, `MCP_WRITER_SUBJECTS`. |
| `render.yaml` | AuthKit domain, public URL, allowlist (owner as writer). |
| `docs/guides/connect-agents.md` | Claude Code, Codex, Cursor, VS Code/Copilot. |
| `docs/runbooks/phase-2-setup.md` | WorkOS settings: CIMD + DCR, resource indicator, allowlist, sign-up off. |
| `tests/unit/test_mcp.py` | Valid/forged/expired/wrong-aud/wrong-iss/HS256/alg=none/agent tokens; allowlist; scope denial; 401 + discovery hint on every method; metadata; proxy issuer check; full initialize → tools/list → ping over HTTP. |
| `tests/exit/test_phase_2.py` | Live: unauthenticated `/mcp` refused with discovery hint; discovery chain reaches AuthKit (CIMD/DCR, JWKS). |

## How to verify

1. Actions → **exit-tests** → Run workflow: "exit tests: 6 run, 0 skipped".
2. Connect a tool with `docs/guides/connect-agents.md`, sign in, call `ping`.

## Results

| Check | Result |
| --- | --- |
| CI (lint, mypy strict, 50+ unit tests) | Pass |
| Exit tests ×3 (Phases 0–2) | Pass — 46599475683, 46599601188, 46599690962 |
| Unauthenticated / garbage-token `/mcp` (GET, POST, DELETE) | 401 with `resource_metadata` |
| Agent sign-in + `ping` | Google Antigravity (registered via CIMD) and a second tool; token passed iss/aud/exp |

## Gate review (2026-12-01)

**T3 security review** (fresh agent): exit tests and live probes pass; JWT verification sound
(RS256 pinned, required claims, fixed JWKS URL, rate-limited key refresh); SDK enforces auth on
every `/mcp` method; no path bypass via the root mount; no secrets in git. Findings, fixed:
- **Medium** — every AuthKit user would have had `read` (with CIMD/DCR, anyone who can sign up).
  Now an explicit allowlist that fails closed (D-021).
- **Low** — AS-metadata proxy 500 on non-JSON and no issuer check; now 502 and issuer-checked.
- Added the missing tests it named (alg=none, scope denial, GET/DELETE 401).
- Accepted as is: JWKS fetch holds a lock up to 10 s on a slow AuthKit (bounded);
  `validate_token_resource` is redundant with our `aud` check (kept the wrong-audience test).

- **What we learned:** MCP SDK 2.x renamed FastMCP → `MCPServer`; AuthKit has no custom scopes,
  so authorization is ours (allowlist + server-side scopes); CIMD works out of the box (Antigravity).
- **Free-tier usage:** WorkOS — 1 user, a handful of sign-ins (limit 1M MAU). Exit tests add no
  Voyage/Groq calls in Phase 2. Render/GitHub minutes small.
- **Decisions:** D-020 (MCP auth design), D-021 (allowlist).
- **Risks / carried forward:**
  - Turn off self sign-up in WorkOS (defence in depth; runbook step 6).
  - Render cold start (~1 min): Antigravity connected fine; other tools may time out on the first
    call after idle — retry.
  - `/docs` and `/openapi.json` are public (no sensitive routes yet); revisit with Phase 3 routes.
  - Prod needs its own AuthKit environment/resource indicator before promotion.
- **Gate decisions (made 2026-12-01):**
  - Agent tools first: Claude Code, Codex, Cursor, VS Code/Copilot, plus Antigravity (D-022).
  - Query-catalogue: numeric scope filters + department/owner in; email, HTML/VTT/SRT and
    standalone images out for now (D-023, closes D-005).
  - User access control (DB-backed roles, 50-user cap, admin endpoint) planned for Phase 9;
    D-021 allowlist stays until then (D-024).
- **Go / reorder / stop for Phase 3:** **go** — approved by the user 2026-12-01 (D-025).
