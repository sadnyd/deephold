# Hosted web app setup (D-035) — user tasks

The upload page now also runs as a static site on **Vercel** (`web/`). Signed-in users can upload and
see every stored file (path, version, processing status, size, last update; fuzzy search; deleted
files on request). It signs in through the same WorkOS AuthKit and allowlist as MCP (D-021, D-026):
`MCP_WRITER_SUBJECTS` can upload and list, `MCP_READER_SUBJECTS` can list only.

Do the steps in order. Nothing here is a secret.

## 1. Create the Vercel project [USER]

1. Sign up at <https://vercel.com/signup> with GitHub, **Hobby** plan (free, no card).
2. **Add New → Project** → import the `deephold` repository.
3. **Root Directory:** `web`. Framework preset: **Other** (`web/vercel.json` sets the build
   command `node build.mjs` and output `dist`; there is nothing to install).
4. **Environment Variables** (Production):

   | Name | Value |
   | --- | --- |
   | `DEEPHOLD_API_URL` | `https://deephold-api-dev.onrender.com` |

   `WEB_APP_URL` is optional: by default the build uses the project's production domain
   (e.g. `https://deephold.vercel.app`). Set it only if you add a custom domain.
5. **Deploy.** Note the production URL (Project → Domains), e.g. `https://deephold.vercel.app`.
   Open `<url>/client-metadata.json`: `client_id` must equal that exact URL.

Production branch: Vercel deploys `main` to production. To try this branch first, deploy it once
as production from the Vercel dashboard (Deployments → ⋯ → Promote) or set the production branch
to `web-ui` temporarily. Preview deployments (other URLs) **cannot sign in**: AuthKit only knows the
production redirect.

## 2. Tell the API about the site [USER → agent]

Send the production URL from step 1 to the agent. `WEB_APP_URL` lives in `render.yaml` (Blueprint
managed, so a value typed in the Render dashboard would be overwritten by the next Blueprint sync):
the agent sets it there (https origin, no path, e.g. `https://deephold.vercel.app`), and the change
reaches `deephold-api-dev` with the next merge to `main` and deploy.

This turns on CORS for exactly that origin and lets the token exchange accept its redirect. A bad
value (http, a path) stops the API at startup, so check `/health` after the deploy.

## 3. Let the browser PUT to B2 from the new origin [USER]

Same CLI as `phase-3-setup.md` §1. This **replaces** the bucket's CORS rules, so list both origins:

```bash
b2 bucket update --cors-rules '[{"corsRuleName":"deephold-dev-upload","allowedOrigins":["https://deephold-api-dev.onrender.com","https://deephold.vercel.app"],"allowedOperations":["s3_put","s3_head"],"allowedHeaders":["content-type"],"exposeHeaders":["etag"],"maxAgeSeconds":3600}]' deephold-storage
```

Replace `https://deephold.vercel.app` with your production URL. Confirm with
`b2 bucket get deephold-storage`.

## 4. WorkOS redirect (only if sign-in shows a redirect error) [USER]

CIMD is on, so AuthKit should accept the site from its `client-metadata.json` with no change. If it
reports an unknown redirect URI: WorkOS dashboard → staging environment → **Redirects** → add
`https://<your-site>/` (with the trailing slash).

## 5. Check it [agent or USER]

1. Open the site, **Sign in**, finish AuthKit, land back on the site signed in.
2. **Stored files** lists what is in the catalog (the first load can take ~1 min while Render wakes).
3. Upload one small file; it appears at the top of the list with status `uploaded`, then
   `metadata extracted` after **Refresh**.

## Notes

- Access tokens are short-lived and kept in `sessionStorage` only; when one expires the page asks
  you to sign in again (no refresh tokens in the browser, D-030).
- The listing is the Neon catalog (the source of truth for what is stored in B2), not a raw bucket
  listing, so half-finished uploads (`pending_upload`) and orphaned objects are not shown as files.
- `https://deephold-api-dev.onrender.com/upload` serves the same page (same `web/src/` files), so it
  has the stored-files list too once the API is deployed. It needs no Vercel or CORS setup.
