# Progress

Short, current state only. History lives in git, `CHANGELOG.md` and `docs/phases/`.

## Now

- **Current phase:** 2 — MCP server and agent auth (Phases 0–1 done, D-016, D-019)
- **Status:** Phase 2 complete; `/mcp` live with allowlist; exit tests 3/3 after review fixes
- **Blocked on:** nothing
- **Next:** user approves Phase 2 gate → Phase 3 (store and find files)

## Phase 2 checklist

- [x] MCP server at `/mcp` (MCP SDK 2.x `MCPServer`, stateless streamable HTTP) in the API (D-020)
- [x] WorkOS AuthKit: protected-resource metadata, AS metadata proxy, RS256 JWT verification (iss, aud, exp)
- [x] Tool `ping`: caller identity, scopes, server status
- [x] Scopes `read` / `write` / `metadata:write`, granted server-side; access is an allowlist of user ids, fail closed (D-021)
- [x] Connection guides: Claude Code, Codex, Cursor, VS Code/Copilot (`docs/guides/connect-agents.md`)
- [x] Unit tests incl. full initialize → tools/list → ping over HTTP; `tests/exit/test_phase_2.py`
- [x] [USER] WorkOS: AuthKit `artistic-peacock-83-staging.authkit.app`; CIMD + DCR on (verified in metadata); resource indicator set
- [x] Deployed (`2aac382`); exit tests (Phases 0–2, 6 tests) green 3 runs in a row: 46594322432, 46594434469, 46594517307
- [x] [USER] Two agent tools signed in and called `ping` (2026-12-01): Google Antigravity (registered via CIMD) + a second tool; token passed iss/aud/exp; scopes `read`
- [x] T3 security review; findings fixed and redeployed (`28337eb`, exit tests 3/3); gate review in `docs/phases/phase-2.md`
- [ ] [USER] Approve the Phase 2 gate + gate decisions (harnesses first; D-005)

Phases 0–1: done and approved (D-016, D-019); reports in `docs/phases/`.

## Parked (later phases — do not build yet)

- Prod Render services (`deephold-api`, `deephold-worker`) + prod hooks/URLs: add before the first promotion (D-015).
- Parsing: Xberg on Render + LlamaParse fallback — decided (D-014); build in Phase 4, add `xberg` dependency then.
- Query-catalogue additions (email, HTML, VTT/SRT, images, numeric scope filters, department field) — decide at Phase 2 gate (D-005).

## Free-tier usage

Per exit-test run: 1 Voyage embedding (~5 tokens), 1 Groq completion (<300 tokens), 3 tiny B2 ops ×2, Neon and Qdrant round trips. ~7 runs so far plus one scheduled run per day — negligible against every free limit. Render: build minutes and short awake periods.
