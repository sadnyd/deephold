# Phase 3 setup — user tasks

## 1. B2 CORS rule (needed for the browser upload page)

Browsers PUT file bytes straight to B2 with a presigned URL (D-027), so the dev bucket must allow
cross-origin PUTs from the API's origin. Scripts and `curl` do not need this.

The Backblaze web console cannot create upload (`s3_put`) rules: its CORS dialog only offers
download sharing. Leave that dialog on **"Do not share any files with any origin"** and set the rule
with the B2 command-line tool instead (bucket `deephold-storage`).

1. Install the CLI: `brew install b2-tools`
2. Sign in to B2 (you type the key; use a key that can update buckets, e.g. the master key):
   `b2 account authorize`
3. Check the bucket's current settings (note `bucketType`):
   `b2 bucket get deephold-storage`
4. Set the rule (this replaces any existing CORS rules on the bucket; bucket type is unchanged):

```bash
b2 bucket update --cors-rules '[{"corsRuleName":"deephold-dev-upload","allowedOrigins":["https://deephold-api-dev.onrender.com"],"allowedOperations":["s3_put","s3_head"],"allowedHeaders":["content-type"],"exposeHeaders":["etag"],"maxAgeSeconds":3600}]' deephold-storage
```

5. Confirm: `b2 bucket get deephold-storage` shows the rule under `corsRules`. The console dialog
   will then say custom rules are in place. Changes take about a minute.

Only that origin, only PUT/HEAD. If the CLI asks for a bucket type, pass the `bucketType` from
step 3 unchanged (do not switch a private bucket to public).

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

## 4. GitHub: values for the Phase 3 exit test (D-031) — before merging it

The exit test uploads to Neon dev and B2 directly from GitHub Actions, so the `dev` environment
needs the same values the **API** service has on Render (copy them from the Render dashboard →
`deephold-api-dev` → Environment). Repo → **Settings → Environments → dev**:

| Kind | Name | Value |
| --- | --- | --- |
| Secret | `DATABASE_URL` | Neon **dev** branch, pooled connection string |
| Secret | `B2_KEY_ID` | the API's B2 key id |
| Secret | `B2_APPLICATION_KEY` | the API's B2 application key |
| Variable | `B2_ENDPOINT` | e.g. `s3.us-east-005.backblazeb2.com` |
| Variable | `B2_BUCKET` | `deephold-storage` |

Without them the exit tests are skipped, and the workflow fails on skips by design.
