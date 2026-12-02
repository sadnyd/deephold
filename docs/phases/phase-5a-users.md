# Mid-phase 5a — Multiple users, private workspaces (plan, for approval)

Status: **approved 2026-12-02 (D-043)**, built and deployed to dev (PR #16); exit test green on `main` once (run 46797009409). Recommended answers to Q1–Q3 taken. Side track like
D-035 / D-042: runs between Phase 5 and Phase 6 and moves part of the parked Phase 9 user-access
work (D-024) forward. This file is the build spec. Tier of the whole track: **T3**
(auth + data model + more than one service); pieces are delegated as tagged below.

## 1. What the user asked for

- Up to **5 users** can sign in and use the MCP server (and the web app / REST API, same tokens).
- The first 5 people to sign in are **admitted automatically**.
- After that, the owner **adds and removes users by hand** (admin API + a CLI script; no UI yet).
- Each user sees **only their own files** (private workspace per user).

## 2. Before D-043 (why only one user worked)

| Piece | Before D-043 | File |
| --- | --- | --- |
| Who may call | Env allowlist `MCP_READER_SUBJECTS` / `MCP_WRITER_SUBJECTS` in `render.yaml` (D-021); one writer id | `api/mcp_server.py:48` `scopes_for`, `render.yaml:27` |
| Token check | `WorkOSTokenVerifier.verify_token` — one verifier for `/mcp` and REST | `api/mcp_server.py:91`, `api/uploads_api.py:43` |
| Whose data | Everything uses `DEFAULT_WORKSPACE = "default"` | `shared/catalog.py:29`; used in `api/file_tools.py`, `api/upload_service.py`, `api/main.py`, `shared/search.py`, `shared/parsed.py` |
| Storage already per-workspace | `documents.workspace_id`, live-path unique per workspace, B2 key `{env}/raw/{workspace}/…`, dedup by hash *within* a workspace, Qdrant payload `workspace` (indexed) and filtered in search | `migrations/versions/0002_catalog.py`, `shared/blobstore.py:19`, `shared/uploads.py:314`, `shared/vectors.py:204`, `workers/stage5.py:91` |

So the data layer is already partitioned by `workspace_id`; the work is (a) a users table that
replaces the env allowlist and (b) passing the **caller's** workspace everywhere the code now
passes `DEFAULT_WORKSPACE`. No change to existing tables, locators or Qdrant collections.

## 3. Design

### 3.1 Users table (migration `0006_users`, additive)

```
users
  user_id        text PRIMARY KEY          -- WorkOS `sub`
  workspace_id   text NOT NULL UNIQUE      -- 'default' for the owner; 'w_' + 12 hex for others
  role           text NOT NULL             -- 'writer' | 'reader'
  status         text NOT NULL             -- 'active' | 'removed' | 'waiting'
  admitted_by    text NOT NULL             -- 'auto' | 'seed' | 'admin:<user_id>' | 'cli'
  email          text NULL                 -- display only, from the token if present
  created_at, updated_at, last_seen_at timestamptz

user_events (audit, append-only)
  id bigserial, at timestamptz, actor text, user_id text, action text, detail jsonb
```

- **Owner seed (as built):** `OWNER_USER_ID` (in `render.yaml`) gets a row `active / writer /
  workspace 'default' / admitted_by 'seed'` on their first sign-in after deploy, so the owner keeps
  every file already stored. No data moves, and the migration needs no env value.
- New users get a fresh random `workspace_id` (`w_` + 12 hex). Never derived from the WorkOS id
  (ids would then show up in B2 keys and Qdrant payloads).

### 3.2 Seats and admission

Settings (env, `shared/config.py`): `OWNER_USER_ID`, `AUTO_ADMIT_LIMIT=5`, `MAX_USERS=10` (hard
ceiling, protects free-tier quotas), `NEW_USER_ROLE=writer`. (No `ADMIN_SUBJECTS`: admin is the
internal token, §3.5.)

On every verified token (`verify_token`, after JWT checks, before scopes):

| Caller's row | Result |
| --- | --- |
| `active` | Admitted with the row's role and workspace; `last_seen_at` updated (at most once a minute) |
| `removed` | Refused. Never re-admitted automatically; only an admin can restore |
| `waiting` | Signed in, **no scopes** (see 3.3) |
| none, auto-admitted ever < `AUTO_ADMIT_LIMIT` | Insert `active`, `admitted_by 'auto'`, audit `auto_admit` |
| none, 5 auto-admissions used | Insert `waiting`, audit `waitlisted`; signed in, no scopes |

- The "count then insert" runs in one transaction under `pg_advisory_xact_lock(<users-lock>)`, so
  two first sign-ins at the same moment cannot both take seat 5.
- **Auto-admission is one-shot (Q1):** it counts rows ever created with `admitted_by = 'auto'`,
  whatever their status now. Once 5 people have been auto-admitted it stops for good; removing
  someone does not reopen it. From then on every new user is a manual add.
- **Manual add above 5 (Q2):** admins may add up to `MAX_USERS = 10` active users;
  `AUTO_ADMIT_LIMIT` only governs the automatic path.
- **Role (Q3):** auto-admitted users are `writer` in their own workspace (`NEW_USER_ROLE`).
- Lookups are cached in-process for 30 s (`user_id → row`), so a removal takes effect within 30 s
  without waiting for the token to expire. Cache is cleared on any admin change made through this
  API instance.

### 3.3 Refused vs. waiting callers

Returning `None` from the verifier gives a bare 401, which makes MCP clients loop on re-auth and
tells the person nothing. Instead (as D-024 intended): a valid token for a `waiting` user is
accepted with **empty scopes**. `ping` stops requiring `read` and reports
`{"access": "waiting", "reason": "all 5 seats are taken; ask the owner to add you"}`; every other
tool already fails with "needs the 'read' scope". `removed` users and `ai_agent` tokens are still
refused outright (401).

### 3.4 Caller → workspace in every tool

- New `shared/users.py`: `UserStore` (get, admit, list, add, set_role, remove, restore, audit) and
  a `Caller(user_id, workspace, role, scopes)` dataclass.
- `api/mcp_server.py`: `require_scope(scope) -> Caller` (looks the caller's row up from the
  cache by `token.subject`). The SDK's `AccessToken` is not extended.
- REST: `bearer_scope` returns `Caller` the same way.
- Replace every request-path use of `DEFAULT_WORKSPACE` with `caller.workspace`:
  `api/file_tools.py` (Catalog factory, download), `api/files_api.py`, `api/upload_service.py`,
  `api/search_tools.py` → `shared/search.py`, `read`/outline via `shared/parsed.py`.
  `DEFAULT_WORKSPACE` stays only as the owner's workspace id and in internal/test code.
  Make the `workspace` argument **required** (no default) in `Catalog`, `ParsedStore`,
  `SearchService`, so a missed call site fails type-checking instead of silently reading `default`.
- **Not-found, not forbidden:** another user's `doc_id` or locator returns the same "no such file"
  as a doc that does not exist (no existence leak).
- Worker: unchanged — it already carries `workspace_id` from the row into B2 keys and Qdrant.
- Query-embedding cache (keyed by query text) stays shared: it holds vectors of query strings only,
  no document data. Dedup stays per workspace (already), so identical bytes from two users are
  stored twice — accepted.
- Internal `POST /internal/reprocess` gains an optional `workspace` (default `default`).

### 3.5 Admin API and CLI (manual add / remove)

Endpoints on the API, guarded by the existing `INTERNAL_API_TOKEN` (fails closed if unset):

| Method | Path | Does |
| --- | --- | --- |
| GET | `/internal/users` | List users: id, email, role, status, workspace, file count, last seen; seats used / limits |
| POST | `/internal/users` | `{user_id, role}` — add (or approve a `waiting` row) as `active`; refused above `MAX_USERS` |
| PATCH | `/internal/users/{user_id}` | `{role}` or `{status: "active"}` (restore a removed user) |
| DELETE | `/internal/users/{user_id}` | Set `removed` (soft). Files kept; workspace untouched |

- `scripts/users.py` (stdlib + httpx): `list`, `add <user_id> [--reader]` (also approves a waiting
  user), `remove <user_id>`, `restore <user_id>`, `role <user_id> reader|writer`. Reads
  `DEEPHOLD_API_URL` and `INTERNAL_API_TOKEN` from env; never prints the token.
- `.github/workflows/manage-users.yml` (`workflow_dispatch`, inputs: action, user_id, role) runs the
  same script with the `dev` environment secret — lets the owner manage users from the GitHub UI
  without a local secret (cloud-only rule).
- The owner learns a new person's user id from `list` (waiting rows show email when the token
  carries it) or from that person's `ping`.
- Every change writes `user_events` (`actor = 'cli'`) and a structured log line (no emails in logs).
- Why the internal token and not an OAuth admin role: the CLI cannot do a browser OAuth flow, and
  the internal token already exists, is a secret, and is held only by Render + GitHub. An
  OAuth-based admin (for a future admin page) is parked.

### 3.6 Removing a user's data

Out of scope here. Removing access keeps the workspace's rows, B2 objects and Qdrant points.
A hard purge of a workspace is destructive (needs the owner each time) and is parked.

### 3.7 WorkOS

- Self sign-up in AuthKit must be **on** for strangers to register (D-021 asked to keep it off).
  With the seat cap and waitlist the API, not WorkOS, is the gate. Turn it on only after this
  ships and the isolation tests pass.
- Optional defence: restrict sign-up to Google/GitHub social login in AuthKit to cut throwaway
  email accounts.

## 4. Risks and limits

- **Shared free-tier quotas.** Voyage (~3 req/min no-card), Groq, LlamaParse credits (80 % cap)
  and B2/Neon storage are shared by all users; one heavy uploader slows everyone's indexing.
  Mitigation now: `MAX_USERS` ceiling and the existing per-upload size cap. Per-workspace storage /
  page quotas parked (propose if it bites).
- **Isolation bug = data leak.** Every read path must filter by workspace. Mitigation: required
  `workspace` argument, T3 review by a fresh agent, and the isolation tests below.
- **Free tiers may train on inputs** (AGENTS.md §9): new users must be told to upload only
  non-confidential files. Put this in the sign-in guide.
- **Exit tests and CI** keep using the `default` workspace; they must still pass unchanged.

## 5. Tasks (`‖` = parallel, `→` = after)

1. [x] [USER] Approve this plan and answer Q1–Q3 → D-043 (2026-12-02).
Status of 2–7 (2026-12-02): built and merged (PR #16), deployed to dev. T3 review by a fresh agent: no high; one medium (emails in Actions logs) and two lows fixed — details in CHANGELOG. Per-workspace upload caps parked.

2. T2 Migration `0006_users` + `shared/users.py` (`UserStore`, admission with advisory lock, audit)
   + unit tests  ‖  T1 config: `OWNER_USER_ID`, `AUTO_ADMIT_LIMIT`, `MAX_USERS`,
   `NEW_USER_ROLE` in `shared/config.py` and `render.yaml` (no `ADMIN_SUBJECTS`, §3.5).
3. → T3 Verifier: replace env allowlist with `UserStore`; waiting = empty scopes; `ping` reports
   access state; `require_scope` / `bearer_scope` return `Caller`.
4. → T2 Thread `caller.workspace` through files, upload, download, read, search (required
   argument); not-found for other workspaces.
5. ‖ (with 4) T2 Admin endpoints `/internal/users*`  →  T1 `scripts/users.py` +
   `manage-users.yml` workflow + runbook `docs/runbooks/manage-users.md`.
6. → T2 Tests: unit (admission race, cap, removed never re-admitted, waiting gets no scopes,
   cache expiry); integration on dev Neon/Qdrant (two workspaces: list, find, get, read by locator,
   semantic + keyword search, download, delete/restore — zero cross-hits; same bytes in both →
   no cross-dedup).
   *As built:* unit tests (`tests/unit/test_users.py`, rewritten verifier tests in `test_mcp.py`)
   and exit test `tests/exit/test_phase_5a.py` (admission SQL on scratch tables in dev Neon, a
   concurrent sign-in burst, two-workspace isolation on the real stores). No database is reachable
   outside the cloud, so the SQL is first exercised by that exit test.
7. → T3 Fresh-agent security review of the diff (auth + data model rule, AGENTS.md §4).
8. [USER] Deploy; turn on AuthKit self sign-up; a second account signs in (auto-admitted), uploads,
   and confirms it cannot see the owner's files; owner runs `users.py list` / `remove` / `restore`.
9. T1 Record: PROGRESS, DECISIONS (D-043; D-021 superseded; D-024 updated: cap and timing),
   design.md (users + workspaces), architecture.md (env vars), harness guides (new-user note),
   CHANGELOG.

**Done when:** all earlier exit tests pass; the isolation integration test passes 3 runs in a row
on dev; the live two-account check in step 8 is recorded; no secrets in the diff.

## 6. Answered questions (2026-12-02, all as recommended)

- **Q1** Auto-admission stops for good after 5 auto-admitted users ever; a freed seat is not
  refilled automatically — only manual adds after that.
- **Q2** The owner may add people manually beyond 5, up to `MAX_USERS = 10` active.
- **Q3** Auto-admitted users are `writer` in their own workspace.

## 7. Decision

Recorded as **D-043** in `docs/DECISIONS.md`.
