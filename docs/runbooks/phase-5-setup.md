# Phase 5 setup (user tasks)

Steps 1 and 2 are done (the Phase 5 exit test runs with no skips). Step 3 is open: the Voyage
no-card rate limit slows indexing and has failed the Phase 1 health check (`voyage: 429`) once. Never
paste key values into chat.

## 1. Render — Voyage key on the API

`semantic_search` embeds the agent's query on the API (D-018, D-041).

1. Render dashboard → **deephold-api-dev** → **Environment**.
2. Add `VOYAGE_API_KEY` with the **same value** the worker (`deephold-worker-dev`) already has.
3. Save (Render redeploys the API).

## 2. GitHub — search credentials for the exit tests

The Phase 5 exit test runs the search service against dev Qdrant and Voyage.

GitHub → repo **Settings** → **Environments** → **dev**:

| Kind | Name | Value |
| --- | --- | --- |
| Variable | `QDRANT_URL` | the Qdrant cluster URL (same as on Render) |
| Secret | `QDRANT_API_KEY` | the Qdrant API key (same as on Render) |
| Secret | `VOYAGE_API_KEY` | the Voyage key (same as on Render) |

## 3. Voyage rate limit (decide now)

Accounts without a payment method are limited to a few requests and about 10K tokens per minute.
Indexing waits for the limit and search falls back to BM25 when it is hit. If that proves too
slow, adding a payment method in the Voyage dashboard raises the limits while the 200M-token
grant stays free; then set `VOYAGE_RPM` / `VOYAGE_TPM` on both Render services to the new limits.
