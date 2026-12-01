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
5. **Allowlist (D-021).** Only WorkOS user ids listed in `render.yaml` can use the server:
   `MCP_WRITER_SUBJECTS` (read + write) or `MCP_READER_SUBJECTS` (read only). Yours is listed as a
   writer. To add a person, sign them in once, take `user_id` from the agent's 401 log or from the
   WorkOS dashboard (Users), and add it there.
6. **Recommended:** WorkOS → Authentication → turn **off self sign-up** (or restrict it to invited
   users), so strangers cannot even create an account in your AuthKit.
