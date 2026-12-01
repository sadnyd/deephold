# Runbook — Phase 1 setup (user tasks)

Phase 1 adds `/health/deep`: one real round trip to every service from the API and from the worker.
It needs the service keys in Render and one shared token. Never paste a key into chat or the repo.

## 1. Shared token

Generate it in your own terminal:

```bash
openssl rand -hex 32
```

Save the output as `INTERNAL_API_TOKEN` in three places:

| Where | How |
| --- | --- |
| Render → `deephold-api-dev` | Environment → add variable |
| Render → `deephold-worker-dev` | Environment → add variable |
| GitHub → Settings → Environments → `dev` | Add environment secret |

## 2. Service keys in Render

Both services: B2, `DATABASE_URL`, Qdrant. Worker only: `VOYAGE_API_KEY`, `GROQ_API_KEY`
(the API gets Voyage in Phase 5; it never needs Groq — D-018).

| Key | Value from |
| --- | --- |
| `B2_ENDPOINT` | `https://s3.us-east-005.backblazeb2.com` |
| `B2_BUCKET` | `deephold-storage` |
| `B2_KEY_ID`, `B2_APPLICATION_KEY` | B2 application key `deephold-dev` |
| `DATABASE_URL` | Neon **`dev`** branch, pooled connection string |
| `QDRANT_URL`, `QDRANT_API_KEY` | Qdrant cluster URL and API key |
| `VOYAGE_API_KEY` | Voyage key |
| `GROQ_API_KEY` | Groq key |

`WORKER_BASE_URL` (API only) comes from `render.yaml`; nothing to enter.
If Render shows these names with empty values after the Blueprint syncs, fill them in there.

## 3. Check

After the merge to `main` deploys, run **exit-tests** from the Actions tab. If a check fails, the
log names the service and, for missing settings, the variable name (never its value).

| Symptom | Likely cause |
| --- | --- |
| 401 from `/health/deep` | GitHub secret and Render value of `INTERNAL_API_TOKEN` differ |
| 503 "INTERNAL_API_TOKEN not configured" | Token not set on that Render service |
| `neon: ... alembic not run` | Worker could not reach Neon at start; check `DATABASE_URL` on the worker |
| `qdrant: ...` inference / model error | Cloud Inference (BM25) not available on the cluster — tell the agent |
| `voyage: 429` | Free rate limit without a payment method; re-run after a minute |
