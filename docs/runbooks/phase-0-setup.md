# Runbook — Phase 0 setup (user tasks)

Everything here needs you: signing up and pasting keys into secret stores.
An agent cannot do these for you. Work top to bottom; tick each box in `docs/PROGRESS.md` as you go.

**Golden rules**
- Never paste a key into chat, a commit, an issue or a doc. Keys go only into Render environment variables and GitHub secrets.
- No card or prepayment on any service (D-011, D-013, D-015). If a signup asks for one, stop and tell the agent.
- Use non-confidential sample documents until a paid, no-training tier is in place.

## 1. Region — decided

US East (D-012): Render **Virginia**, Neon/Qdrant AWS **us-east-1**, B2 **US East**.

## 2. Create accounts and resources (all free, no card)

| # | Service | Do this | Note down (not the secret) |
| --- | --- | --- | --- |
| 2.1 | GitHub | Done: `sadnyd/deephold` | — |
| 2.2 | Render | **First merge `phase-0` into `main`** (the Blueprint reads `render.yaml` from `main`; the deploy runs this triggers fail until step 3 — expected). Then sign up with GitHub → **New → Blueprint** → pick `sadnyd/deephold`, branch `main` → apply. It creates and builds `deephold-api-dev` and `deephold-worker-dev` (free, Virginia) | Both service URLs (`https://….onrender.com`) |
| 2.3 | Render | For each service: **Settings → Deploy Hook** → copy the URL (it is a secret) | — |
| 2.4 | Backblaze B2 | Sign up with region **US East** (chosen at signup) → create a **private** bucket `deephold-<something>` (names are global) → create an application key limited to that bucket (read + write) | Bucket name, S3 endpoint |
| 2.5 | Neon | Sign up → create project `deephold` in **AWS US East 1 (N. Virginia)** → create a branch `dev` from the default `production` branch | Project ID, branch names |
| 2.6 | Qdrant Cloud | Sign up → create a **Free** cluster on AWS **us-east-1** (or the nearest US East offered) → create an API key | Cluster URL |
| 2.7 | WorkOS | Sign up → use the free staging environment | Client ID |
| 2.8 | Voyage AI | Sign up → create an API key | — |
| 2.9 | Groq | Sign up → create an API key | — |

LlamaParse waits until Phase 4. Prod Render services are added before the first promotion.

## 3. Put secrets and variables in place

**GitHub → repo → Settings → Environments:** create `dev`. Add two secrets:

| Secret | Value from |
| --- | --- |
| `RENDER_API_DEPLOY_HOOK_URL` | Deploy hook of `deephold-api-dev` (2.3) |
| `RENDER_WORKER_DEPLOY_HOOK_URL` | Deploy hook of `deephold-worker-dev` (2.3) |

**GitHub → Settings → Secrets and variables → Actions → Variables (repository):**

| Name | Value |
| --- | --- |
| `API_BASE_URL_DEV` | URL of `deephold-api-dev` (2.2) |
| `WORKER_BASE_URL_DEV` | URL of `deephold-worker-dev` (2.2) |

**Phase 1 keys** (store now so they are ready; name each exactly as in `.env.example`):
B2 key + endpoint + bucket, Neon `dev` connection string, Qdrant URL + key, Voyage key, Groq key.
Put them in each Render service's **Environment** tab. Phase 0 code does not read them.

## 4. First deploy and exit test

1. With steps 2–3 done, re-run **deploy-api** and **deploy-workers** on `main` from the Actions tab
   (later pushes to `main` run them automatically). Each calls its Render deploy hook and waits until
   `/health` reports the commit.
2. **exit-tests** runs after the deploys. It must pass with **no skipped tests**, three runs in a row
   (re-run it from the Actions tab).
3. Tell the agent the result; it updates `PROGRESS.md` and writes the Phase 0 gate notes.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| deploy: secret or variable missing | Hook secret not in the GitHub `dev` environment, or `*_BASE_URL_DEV` not set |
| deploy: hook call fails (4xx) | Hook URL copied wrong or regenerated in Render; copy it again |
| deploy: waits 20 min then fails | Render build failed; open the service's **Events / Logs** in Render |
| First request slow or times out | Free service was asleep (15 min idle); it wakes in up to ~1 min |
| exit-tests fail on SKIPPED | `API_BASE_URL_DEV` or `WORKER_BASE_URL_DEV` not set |
