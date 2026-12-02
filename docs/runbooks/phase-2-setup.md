# Runbook — Phase 2 setup (user tasks)

WorkOS **Staging** environment. Nothing here is a secret except where marked.

1. **AuthKit domain.** Dashboard → Authentication → AuthKit (or Domains). It looks like
   `something.authkit.app`. Tell the agent; it goes into `render.yaml` as `AUTHKIT_DOMAIN`.
2. **Client registration for MCP.** Connect → Configuration → MCP Auth: enable
   **Client ID Metadata Document (CIMD)** and **Dynamic Client Registration** (for tools that
   don't support CIMD yet).
3. **Resource indicator.** Same area → Resource Indicators → add
   `https://deephold-api-dev.onrender.com/mcp` → "…" → **Set as default**. Without it, tokens
   carry the wrong audience and the server rejects them.
4. **Sign in from two agent tools** using `docs/guides/connect-agents.md`, call `ping` in each, and
   tell the agent which tools worked (and paste what `ping` returned — it contains no secrets).
5. **Who has access.** Superseded by D-043: users live in the Neon `users` table, see
   `docs/runbooks/manage-users.md`. (Was: the `MCP_*_SUBJECTS` allowlist, D-021.)
6. **Self sign-up:** D-043 is deployed; keep sign-up off until its exit test (`test_phase_5a.py`)
   is green 3 runs in a row (green once so far), then turn it on so up to 5 people can join (`docs/runbooks/manage-users.md`).
