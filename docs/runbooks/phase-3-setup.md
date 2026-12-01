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

## 2. WorkOS redirect URI (needed for the upload page)

Given when the page is built (D-026).

## 3. Sample documents

20+ mixed, non-confidential files — list in `docs/PROGRESS.md` (Phase 3 checklist).
