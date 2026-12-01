# Phase 3 setup — user tasks

## 1. B2 CORS rule (needed for the browser upload page)

Browsers PUT file bytes straight to B2 with a presigned URL (D-027), so the dev bucket must allow
cross-origin PUTs from the API's origin. Scripts and `curl` do not need this.

Backblaze web console → **Buckets** → the dev bucket → **CORS Rules** → *Use custom rules* → paste:

```json
[
  {
    "corsRuleName": "deephold-dev-upload",
    "allowedOrigins": ["https://deephold-api-dev.onrender.com"],
    "allowedOperations": ["s3_put", "s3_head"],
    "allowedHeaders": ["content-type"],
    "exposeHeaders": ["etag"],
    "maxAgeSeconds": 3600
  }
]
```

Only that origin, only PUT/HEAD. Tell the agent when it is saved; the upload-page test checks it.

## 2. WorkOS: let the upload page sign in (D-026)

The page at `https://deephold-api-dev.onrender.com/upload` is an OAuth public client identified by
its Client ID Metadata Document (CIMD), `https://deephold-api-dev.onrender.com/upload/client-metadata.json`,
which lists the redirect URI `https://deephold-api-dev.onrender.com/upload`. CIMD is already on
(Phase 2), so sign-in may work with no change. If AuthKit shows a redirect-URI error:

WorkOS dashboard → the staging environment → **Redirects** (AuthKit) → add
`https://deephold-api-dev.onrender.com/upload`.

Then open the page, click **Sign in**, and upload one small file. Your WorkOS user must be in
`MCP_WRITER_SUBJECTS` (D-021) — it already is for MCP.

## 3. Sample documents

20+ mixed, non-confidential files — list in `docs/PROGRESS.md` (Phase 3 checklist).
