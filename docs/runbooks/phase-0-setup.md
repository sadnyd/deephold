# Runbook — Phase 0 setup (user tasks)

Everything here needs you: signing up, a card, choosing regions, and pasting keys into secret stores.
An agent cannot do these for you. Work top to bottom; tick each box in `docs/PROGRESS.md` as you go.

**Golden rules**
- Never paste a key into chat, a commit, an issue or a doc. Keys go only into the three secret stores below.
- Use one geography for every service (step 1). Record it in `docs/DECISIONS.md`.
- Use non-confidential sample documents until a paid, no-training tier is in place.

## 1. Choose the region

Pick the one geography closest to you that every service offers (for example Singapore or Mumbai; check each console when creating resources). Write the exact region per service into `DECISIONS.md` (D-003).

## 2. Create accounts and resources

| # | Service | Do this | Note down (not the secret) |
| --- | --- | --- | --- |
| 2.1 | GitHub | Create a **private** repo `deephold`; push this folder to it | Repo URL |
| 2.2 | Google Cloud | Create a project; link a billing account (card required); enable **Cloud Run**, **Artifact Registry**, **Secret Manager**, **IAM Credentials** APIs | Project ID, region |
| 2.3 | Google Cloud | Billing → Budgets & alerts → create a budget for this project (e.g. a small monthly amount) with alerts at 50%, 90%, 100% | Budget name |
| 2.4 | Google Cloud | Artifact Registry → create a Docker repository named `deephold` in your region | Repo name |
| 2.5 | Cloudflare | Sign up → R2 → create bucket `deephold` → create an R2 API token scoped to that bucket (read + write) | Account ID, bucket name |
| 2.6 | Neon | Sign up → create project `deephold` in your region → create a branch `dev` | Project ID, branch names |
| 2.7 | Qdrant Cloud | Sign up → create a **Free** cluster in your region → create an API key | Cluster URL |
| 2.8 | Modal | Sign up → Settings → Environments: create `dev` (keep `main` for prod) → create an API token | Workspace name |
| 2.9 | WorkOS | Sign up → create the project (staging environment is free) | Client ID |
| 2.10 | Voyage AI | Sign up → create an API key | — |
| 2.11 | Groq | Sign up → create an API key | — |

LlamaParse waits until Phase 4.

## 3. Let GitHub Actions deploy to Google Cloud without a key file

Use Workload Identity Federation (no long-lived JSON keys). In Cloud Shell (browser, no local install):

```bash
PROJECT_ID=<your-project-id>
REPO=<github-user>/deephold
gcloud iam service-accounts create gh-deployer --project "$PROJECT_ID"
SA="gh-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
for ROLE in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:$SA" --role "$ROLE"
done
gcloud iam workload-identity-pools create github --location global --project "$PROJECT_ID"
gcloud iam workload-identity-pools providers create-oidc github \
  --location global --workload-identity-pool github --project "$PROJECT_ID" \
  --issuer-uri "https://token.actions.githubusercontent.com" \
  --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition "assertion.repository=='${REPO}'"
POOL=$(gcloud iam workload-identity-pools describe github --location global --project "$PROJECT_ID" --format 'value(name)')
gcloud iam service-accounts add-iam-policy-binding "$SA" --project "$PROJECT_ID" \
  --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/${POOL}/attribute.repository/${REPO}"
echo "GCP_WIF_PROVIDER = ${POOL}/providers/github"
echo "GCP_DEPLOY_SA    = ${SA}"
```

## 4. Put secrets and variables in place

**GitHub → repo → Settings → Environments:** create `dev` and `prod`. In each, add:

| Kind | Name | Value from |
| --- | --- | --- |
| Secret | `GCP_WIF_PROVIDER` | Step 3 output |
| Secret | `GCP_DEPLOY_SA` | Step 3 output |
| Secret | `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET` | Step 2.8 |

**GitHub → Settings → Variables (repository):**

| Name | Value |
| --- | --- |
| `GCP_PROJECT_ID` | Step 2.2 |
| `GCP_REGION` | Step 1 |
| `GCP_AR_REPO` | `deephold` |
| `API_BASE_URL_DEV` | Set after the first deploy (step 5) |

**Google Secret Manager and Modal Secrets:** store the Phase 1 keys now so they are ready (R2 token, Neon connection strings for `dev`, Qdrant URL + key, Voyage key, Groq key). Name them exactly as in `.env.example`. Phase 1 code reads them; Phase 0 code does not.

## 5. First deploy and exit test

1. Push to `main` (or run **deploy-api** and **deploy-workers** manually from the Actions tab).
2. Copy the Cloud Run URL from the deploy-api log into the `API_BASE_URL_DEV` variable.
3. Run **exit-tests** from the Actions tab. It must pass with **no skipped tests**.
4. Tell the agent the result; it updates `PROGRESS.md` and writes the Phase 0 gate notes.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `auth` step: permission denied | `attribute-condition` repo name mismatch, or WIF binding missing (step 3) |
| Docker push denied | Artifact Registry repo name/region differs from `GCP_AR_REPO` / `GCP_REGION` |
| Cloud Run deploy: API not enabled | Enable Cloud Run and Artifact Registry APIs (2.2) |
| Modal: environment not found | Create `dev` environment in Modal settings (2.8) |
| exit-tests fail on SKIPPED | `API_BASE_URL_DEV` or Modal secrets missing in the `dev` environment |
