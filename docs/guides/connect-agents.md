# Connect an agent to Deephold (MCP)

Server URL (dev): **`https://deephold-api-dev.onrender.com/mcp`**

Every tool below uses the same flow: add the URL → the tool discovers WorkOS AuthKit from the
server's OAuth metadata → you sign in in the browser → the tool stores the token. Then call
**`ping`**; it returns who you are signed in as, your access (`active` or `waiting`), role,
scopes and the server status.

Each person gets a **private workspace**: you see only files you uploaded. Upload only
non-confidential files — the free tiers behind Deephold may retain inputs.

Tools once connected: `list_files`, `find_files`, `get_file`, `download_file`, `semantic_search`,
`keyword_search`, `read`, and for writers `upload_file`, `delete_file`, `restore_file`.

> The dev server sleeps after 15 idle minutes. The first request can take up to ~1 minute; if a
> tool reports a timeout on first connect, retry once.

## Claude Code

```bash
claude mcp add --transport http deephold https://deephold-api-dev.onrender.com/mcp
```

Start `claude`, type `/mcp`, pick **deephold** → **Authenticate**, and finish the browser sign-in.
Check: ask *"Call the deephold ping tool."* `claude mcp list` shows the server's status.

## Codex (CLI)

```bash
codex mcp add deephold --url https://deephold-api-dev.onrender.com/mcp
```

```bash
codex mcp login deephold
```

Finish the browser sign-in, then in `codex` ask it to call the deephold `ping` tool.
The entry lands in `~/.codex/config.toml` under `[mcp_servers.deephold]` with `url = …`.
On an old Codex build, OAuth for HTTP servers may need `experimental_use_rmcp_client = true`
at the top of that file — check `codex mcp --help`.

## Cursor

Add to `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "deephold": { "url": "https://deephold-api-dev.onrender.com/mcp" }
  }
}
```

Open **Settings → MCP** (Tools & Integrations), find **deephold**, click **Connect / Log in**, and
finish the browser sign-in. Then ask the agent to call `ping`.

## VS Code (GitHub Copilot agent mode)

Command palette → **MCP: Add Server** → **HTTP** → paste the URL → name it `deephold`; or add to
`.vscode/mcp.json`:

```json
{
  "servers": {
    "deephold": { "type": "http", "url": "https://deephold-api-dev.onrender.com/mcp" }
  }
}
```

Click **Start** above the entry; VS Code asks you to sign in. In Copilot Chat (agent mode), ask it
to call `ping`.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Tool says the server needs authentication | Sign-in not done or token expired — re-authenticate |
| Sign-in page errors about the client / registration | CIMD and DCR not enabled in WorkOS (`docs/runbooks/phase-2-setup.md` step 2) |
| Signed in, but every call is 401 | The owner removed your access (D-043), or the resource indicator is missing in WorkOS (`docs/runbooks/phase-2-setup.md` step 3) |
| `ping` says `"access": "waiting"` | All automatic seats are taken; send your `user_id` from `ping` to the owner (`docs/runbooks/manage-users.md`) |
| A tool says it needs a scope | Readers get `read` only; the owner can make you a writer (`docs/runbooks/manage-users.md`) |
| First call times out | Render cold start; retry |
