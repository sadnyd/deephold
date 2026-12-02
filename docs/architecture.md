# Deephold — Cloud Architecture and Free-Tier Stack

> Repo copy of the living doc: https://claude.ai/artifact/SaKHBqMTuopFXJasDQQjHi
> Last synced: 2026-12-02 (repo copy updated to the build; the living doc may lag). Free-tier figures were checked in late 2026 and change often; re-check before relying on a quota.

## Stack

Eight managed services plus one hosted parser, each with a permanent free tier or monthly free credits and **no card required** (D-011, D-013, D-015, D-035), each doing one job.

| Layer | Choice | In use since | Why | Alternatives considered |
| --- | --- | --- | --- | --- |
| Upload API and MCP server | Render free web service (`deephold-api-dev`) | Phase 0 | No card; deploys from `render.yaml`; sleeps after 15 min idle, ~1 min cold start | Google Cloud Run and Modal (card or prepayment needed, D-010, D-013) |
| Ingestion worker | Render free web service (`deephold-worker-dev`) | Phase 0 | Any Python library; isolated from the API; no card | Modal (useful credit needs a card, D-015) |
| Blob storage | Backblaze B2 | Phase 1 | S3 API, 10 GB free, no card | Cloudflare R2 (card before the first bucket, D-011) |
| Catalog, blocks, jobs, users | Neon Postgres | Phase 1 | Scales to zero instead of pausing; `pg_trgm` for fuzzy, regex, exact | Supabase (pauses after 7 idle days) |
| Dense + BM25 search | Qdrant Cloud | Phase 1 (search from Phase 5) | Dense vectors + server-side BM25 + payload filters in one engine | Pinecone; BM25 in Postgres (see compatibility notes) |
| Agent and web sign-in | WorkOS AuthKit | Phase 2 | Spec-compatible OAuth authorization server for MCP (CIMD + DCR) | Supabase Auth |
| Parsing | Xberg in the worker | Phase 4 | MIT, Rust core, ~70 MB; text-and-structure mode fits 512 MB (D-014) | Docling (~1 GB with PyTorch, does not fit) |
| Parsing fallback (scans, unreadable PDFs) | LlamaParse v2 | Phase 4 | Hosted, no local RAM; 10,000 free credits/month (D-038) | — |
| Embeddings | Voyage AI `voyage-4-lite` (1024-d) | Phase 5 | Large one-time free token grant | Qdrant Cloud Inference's free MiniLM (weaker; kept as the fallback) |
| Hosted web app (static) | Vercel Hobby (`web/`) | D-035, setup pending | No card; static files, calls the Render API cross-origin | `/upload` on the Render API serves the same page |
| Tagging LLM | Groq `openai/gpt-oss-120b` | Health check only; tagging in Phase 6 | Free tier, no card; avoids free tiers that train on inputs | Gemini API free tier (trains on inputs) |
| Table queries | DuckDB in the worker | Planned, Phase 7 | Read-only SQL over Parquet, no extra service | — |

**Key decisions:** BM25 lives in Qdrant (Cloud Inference `qdrant/bm25`), not a Postgres extension; exact, phrase and regex search run in Postgres over `blocks.text`. Job dispatch: the API writes a job row in Neon and wakes the worker over HTTP; the worker claims jobs from that table with a lease and retries (D-015) — no queue service (Inngest and Upstash QStash were the alternatives). Scheduled jobs run from GitHub Actions `schedule` (Render cron jobs are paid). CI/CD is GitHub Actions calling Render deploy hooks.

## Constraints

- **Cloud only.** No local databases or self-hosted servers. Every component is managed; development runs in CI or a Codespace.
- **Free tier first.** Permanent free tiers or recurring credits; no expiring trials; no card or prepayment.
- **Compatible platforms.** S3-compatible storage, standard Postgres, Python containers, official MCP SDK.
- **Portable.** Every choice has a paid or self-hosted path with the same API.

## Deployment architecture

![Cloud deployment](img/cloud-deployment.svg)

- **Upload:** the API (Render) writes a catalog row in Neon and returns a presigned B2 PUT URL; on confirm it writes a job row and wakes the worker. MCP `upload_file` (base64, ≤ 10 MB) writes to B2 itself.
- **Ingestion:** the Render worker runs stage 1 (file metadata), stage 2 (Xberg parse, LlamaParse for blank or unreadable PDF pages; parsed JSON to B2 `parsed/`, units and blocks to Neon), stage 4 (chunks in Neon) and stage 5 (Voyage dense + Qdrant BM25 into `{env}_chunks` / `{env}_files`). Stage 3 (Groq tagging) arrives in Phase 6.
- **Query:** agents sign in through AuthKit and call `/mcp` with a bearer token; the server reads Neon (files, blocks, exact/regex search), Qdrant (ranked search), Voyage (query embeddings) and B2 (download links). The web app and REST API use the same tokens.
- **Users (D-043):** the API resolves each verified sign-in to a Neon `users` row (role, private workspace); up to 15 automatic admissions (D-046), then the owner adds users through `/internal/users` (internal token; `scripts/users.py` or the `manage-users` workflow). All users share the free-tier quotas below; `MAX_USERS` (20) caps active users.

## Free tiers in use

| Service | Free allowance | Catch |
| --- | --- | --- |
| Render (API + worker) | 512 MB RAM, 0.1 CPU each; 750 instance hours / workspace / month; no card | Sleeps after 15 min idle, up to ~1 min to wake; may restart any time; ephemeral disk; no free cron or background-worker type |
| Backblaze B2 | 10 GB storage; daily free caps on downloads and API calls; no card | No presigned POST (we use PUT); without a card, exceeding a daily cap blocks requests until the next day |
| Neon | Per project 1 GB storage, 100 CU-hours/month; scale to zero after 5 min; no card | Writes that grow storage fail past 1 GB |
| Qdrant Cloud | 1 node, 0.5 vCPU, 1 GB RAM, 4 GB disk; free BM25 + MiniLM inference | Free cluster suspended after about a week unused (the daily exit-test run keeps it active) |
| WorkOS AuthKit | Free to 1M MAU | Enterprise SSO billed per connection |
| Voyage AI | First 200M tokens per account (voyage-4 models) | One-time grant; without a payment method ~3 requests and ~10K tokens per minute |
| LlamaParse | 10,000 credits / month (`cost_effective` = 3 credits/page) | We stop at 80 % of the monthly credits (D-038) |
| Groq | `gpt-oss-120b`: 30 RPM, 1,000 RPD, 200K tokens/day, no card | Limits per organisation |
| Vercel Hobby | Static hosting, no card | Preview deployments cannot sign in (only the production redirect is registered) |
| GitHub Actions | Free minutes on the repo's plan | Daily scheduled exit-test run counts against them |

## Compatibility notes

- **Native libraries need real containers:** Xberg, and later DuckDB, run in the Render worker. Serverless runtimes without native packages (e.g. Cloudflare Python Workers) were ruled out.
- **Sleeping API host accepted (D-013):** Render's free service wakes in up to ~1 minute after 15 idle minutes. The first tool call after idle may be slow or time out in some harnesses; retry, or move to a paid instance if it hurts.
- **BM25 in Qdrant, not Postgres:** Neon's free Postgres has no BM25 extension we can rely on (ParadeDB `pg_search` was retired on 2026-09-21). Postgres does exact, phrase, regex and fuzzy matching via `pg_trgm`.
- **No private documents on free tiers that may retain or train on inputs.** Upload only non-confidential samples until a paid, no-training tier is in place; tell every new user the same (D-043).
- **Co-locate** everything in US East (D-012): Render Virginia, with Neon, Qdrant and B2 in US East too.

## Limits to watch and upgrade path

| Service | First limit | In practice | Upgrade |
| --- | --- | --- | --- |
| Groq | 200K tokens/day | ~50–100 files/day tagged (estimate) | Developer tier |
| Voyage AI | ~3 requests/min without a card | Binding limit today: slows indexing and can fail the health check; 200M tokens is ample | Add a payment method (grant stays free); pay per token later |
| Neon | 1 GB/project | Keep large parsed JSON in B2 | Launch plan |
| Qdrant | 1 GB RAM | int8-quantised 1024-d vectors keep RAM low (~1 KB per chunk vector) | Standard tier |
| LlamaParse | 10,000 credits/month | Fallback pages only, ≤ 100 pages per file; stops at 80 % | Paid credits |
| Render | 0.1 CPU, 512 MB; 750 h/month shared by all free services | API + worker, both sleeping when idle | Starter instance |
| B2 | 10 GB; daily download/API-call caps | Raw + parsed copies | Add a card; pay per GB |
| WorkOS | 1M MAU | Not a practical limit | $2,500 per extra million |

## Sources

[B2 pricing](https://www.backblaze.com/cloud-storage/pricing) · [Neon free plan](https://neon.com/faqs/free-plan-limits-and-quotas) · [Qdrant clusters](https://qdrant.tech/documentation/cloud/create-cluster/) · [Qdrant Cloud Inference](https://qdrant.tech/cloud-inference/) · [Render free tier](https://render.com/docs/free) · [Render deploy hooks](https://render.com/docs/deploy-hooks) · [Voyage pricing](https://docs.voyageai.com/docs/pricing) · [Groq rate limits](https://console.groq.com/docs/rate-limits) · [WorkOS pricing](https://workos.com/pricing) · [WorkOS MCP auth](https://workos.com/docs/authkit/mcp/authorization) · [Neon pg_search migration](https://neon.com/docs/extensions/migrate-pg-search-to-lakebase-text) · [LlamaIndex pricing](https://www.llamaindex.ai/pricing)
