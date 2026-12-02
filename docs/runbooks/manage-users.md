# Managing users (D-043)

Up to 15 people get access automatically the first time they sign in; each gets a **private
workspace** (they see only their own files; you keep every file stored before D-043 in workspace
`default`). After 15 automatic admissions, automatic access stops for good — even if you remove
someone. New sign-ins then wait (signed in, no access; `ping` tells them to ask you) until you add
them. At most `MAX_USERS` (20) people, you included, have access at once.

Removing someone takes their access away within about 30 seconds. Their files are kept, untouched;
restoring them gives the same files back.

## One-time setup [USER]

1. **Deploy — done** (PR #16, 2026-12-02). The **worker** runs migration `0006` on start (users
   tables); until it has, every sign-in fails (500 on MCP, 503 on REST). If sign-in fails, open
   `https://deephold-worker-dev.onrender.com/health`, then check `/health/deep` shows alembic
   revision `0006`. If the migration failed, the worker log says `alembic upgrade failed`.
2. **Sign in yourself first** (any agent, then `ping`). You are `OWNER_USER_ID` in `render.yaml`:
   `ping` should show `"access": "active", "role": "writer"` and your files are all there.
3. **Open sign-ups in WorkOS** — only after the Phase 5a exit test is green 3 runs in a row
   (green once so far, run 46797009409):
   WorkOS dashboard → staging → Authentication → turn **self sign-up on**. Optional: allow only
   Google/GitHub sign-in, which cuts throwaway email accounts.
4. **Tell new users** to upload only non-confidential files (free tiers may retain inputs), and
   to send you their `user_id` from `ping` if it says they are waiting.

## Day to day

Two ways, same result. Every change is recorded in the `user_events` table.

### From the GitHub website (no secrets on your machine)

GitHub → Actions → **manage-users** → Run workflow → pick an action:

| Action | Needs | Does |
| --- | --- | --- |
| `list` | — | Seats used and every user: status (active / waiting / removed), role, last seen, email masked (`al***@example.com`) so it never lands in Actions logs |
| `add` | `user_id`, role | Give access: a new person, or approve someone waiting (there is no separate `approve`) |
| `restore` | `user_id` | Give a removed person access again (same files) |
| `role` | `user_id`, role | Switch between `writer` (upload, delete) and `reader` (read and search only) |
| `remove` | `user_id` | Take access away; files kept |

The output is in the run's log ("Run" step).

### From a terminal

```bash
export DEEPHOLD_API_URL=https://deephold-api-dev.onrender.com
export INTERNAL_API_TOKEN=...   # from Render → deephold-api-dev → Environment; never commit it
python3 scripts/users.py list            # --emails shows full addresses (local only)
python3 scripts/users.py add user_01ABC...            # --reader for read-only
python3 scripts/users.py remove user_01ABC...
python3 scripts/users.py restore user_01ABC...
python3 scripts/users.py role user_01ABC... reader
```

## Errors

| Message | Meaning |
| --- | --- |
| `all 20 seats are in use; remove someone first` | `MAX_USERS` reached; remove someone or raise `MAX_USERS` in `render.yaml` (free-tier quotas are shared by everyone) |
| `this user already has access` | Nothing to do |
| `the owner cannot be removed` / `is always a writer` | Protects you from locking yourself out |
| `no such user` | They have never signed in and were never added — check the id |

## Owner repair

`OWNER_USER_ID` must be set before anyone signs in; without it the API refuses every sign-in. If
the owner's row ever ends up outside workspace `default` (the API logs `owner row is not in
workspace default`), fix it in the Neon SQL editor — ask an agent for the exact statement first;
it is a hand edit of the `users` table.

## Known limits

- Removing someone is instant on the API process that handled it, and within 30 s on any other
  (today there is one process).
- Everyone shares the free-tier quotas (Voyage, LlamaParse, B2, Neon). There are no per-user
  upload caps yet; if one user's uploads slow indexing for everyone, make them a `reader`.

## Settings (`render.yaml`, `deephold-api-dev`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `OWNER_USER_ID` | your WorkOS id | Owns workspace `default`; cannot be removed |
| `AUTO_ADMIT_LIMIT` | 15 | Automatic admissions, ever |
| `MAX_USERS` | 20 | Active users at once, owner included |
| `NEW_USER_ROLE` | writer | Role for automatic admissions |
