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
5. *(Optional, needed from Phase 3 for uploads.)* Your WorkOS user id (`user_…`, shown by `ping`
   as `user_id`) goes into `MCP_WRITER_SUBJECTS` so you get the `write` and `metadata:write` scopes.
