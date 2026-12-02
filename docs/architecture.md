# Deephold — Cloud Architecture and Free-Tier Stack

> Repo copy of the living doc: https://claude.ai/artifact/SaKHBqMTuopFXJasDQQjHi
> Last synced: 2026-12-01. Free-tier figures were checked in late 2026 and change often; re-check before relying on a quota.

## Recommended stack

Seven core managed services plus one optional parser, each with a permanent free tier or monthly free credits and **no card required** (D-011, D-013), each doing one job.

| Layer | Choice | Why |
| --- | --- | --- |
| Blob storage | Backblaze B2 | S3 API, 10 GB free, no card required |
| Catalog and metadata | Neon Postgres | Scales to zero instead of pausing; `pg_trgm` for fuzzy, regex, exact |
| Dense, sparse and BM25 search | Qdrant Cloud | Dense vectors + server-side BM25 sparse + payload filters in one engine |
| Ingestion workers | Render (second free web service) | Any Python library; isolated from the API; no card (D-015) |
| Upload API and MCP server | Render (free web service) | No card; deploys from `render.yaml`; sleeps after 15 min idle, ~1 min cold start |
| Upload web app (static) | Vercel (Hobby) | No card; static files from `web/`, calls the Render API cross-origin (D-035) |
| Agent auth (OAuth for MCP) | WorkOS AuthKit | Spec-compatible OAuth authorization server for MCP |
| Embeddings | Voyage AI (`voyage-4-lite`) | Large free token grant; Qdrant's free MiniLM is the fallback |
| Tagging LLM | Groq (`gpt-oss-120b`) | Free tier, no card; avoids free tiers that train on inputs |
| Parsing | Xberg on Render | MIT, Rust core, ~70 MB; text-and-structure mode fits the free 512 MB instance (D-014) |
| Hard-to-parse files (fallback) | LlamaParse | Hosted, no local RAM; monthly free credits for scans and complex layouts |

**Key decisions:** BM25 lives in Qdrant, not a Postgres extension (see compatibility notes). Job dispatch: the API writes a job row in Neon and wakes the worker over HTTP; the worker claims jobs from that table and retries (D-015). Scheduled jobs run from GitHub Actions `schedule`.

## Constraints

- **Cloud only.** No local Docker or self-hosted servers. Every component is managed or serverless.
- **Free tier first.** Permanent free tiers or recurring credits; no expiring trials; no card or prepayment.
- **Compatible platforms.** S3-compatible storage, standard Postgres, Python containers, official MCP SDK.
- **Portable.** Every choice has a paid or self-hosted path with the same API.

## Deployment architecture

![Cloud deployment](img/cloud-deployment.png)

- **Upload:** API (Render) writes a catalog row in Neon, returns a presigned B2 PUT URL, writes a job row and wakes the worker.
- **Ingestion:** the Render worker parses the raw file with Xberg (LlamaParse fallback), writes parsed output to B2, updates status and metadata in Neon, upserts vectors into Qdrant; calls Voyage, Groq and (optionally) LlamaParse.
- **Query:** agents sign in through AuthKit, call `/mcp` with a bearer token; the server reads Neon (files, filters), Qdrant (ranked search) and B2 (exact text).
- **Users (D-043):** the API resolves each verified sign-in to a Neon `users` row (role, private workspace); up to 5 automatic admissions, then the owner adds users through `/internal/users` (internal token; `scripts/users.py` or the `manage-users` workflow). All users share the free-tier quotas below; `MAX_USERS` (10) caps active users.

## Free-tier comparison by layer (chosen option first)

| Layer | Service | Free allowance | Catch |
| --- | --- | --- | --- |
| Blob | **Backblaze B2** | 10 GB storage, no card; daily free caps on downloads and API calls | No presigned POST (use PUT); without a card, exceeding a daily cap blocks requests until the next day |
| Blob | Cloudflare R2 | 10 GB-month, 1M write ops, 10M read ops / month, free egress | Payment method required before the first bucket |
| Blob | Supabase Storage | 1 GB, 5 GB egress | Project pauses after a week idle |
| Blob | Neon Object Storage | 5 GB per project | Beta |
| Postgres | **Neon** | 100 projects; per project 1 GB storage, 100 CU-hours/month; scale to zero after 5 min; no card | Writes that grow storage fail past 1 GB |
| Postgres | Supabase | 500 MB, 2 active projects | Auto-pauses after 7 days without DB requests |
| Search | **Qdrant Cloud** | 1 node, 0.5 vCPU, 1 GB RAM, 4 GB disk; free BM25 + MiniLM inference | SPLADE inference is paid |
| Search | Pinecone Starter | 2 GB, 2M write units, 1M read units / month | One project; AWS us-east-1 only |
| Search | Neon Lakebase Search | BM25 + vector extensions in Postgres | Shares 1 GB cap; quickstart needs prepaid AI Gateway credits |
| Workers | **Render** (free web service) | Same free pool as the API (750 h/month); no card | 0.1 CPU, 512 MB; sleeps after 15 min idle; no free cron or background-worker type |
| Workers | Modal | $1 credit / month without a card ($30 with a card) | Useful credit needs a card |
| API host | **Render** | 512 MB RAM, 0.1 CPU, 750 free instance hours / workspace / month; no card | Sleeps after 15 min idle, up to ~1 min to wake; may restart any time; ephemeral disk |
| API host | Modal web endpoint | Inside Modal credits | $30 credits need a card; $1 without |
| API host | Koyeb, Northflank, Fly.io | Small free instances | Card or pre-authorisation required (2026) |
| API host | Hugging Face Spaces | Free CPU Spaces | Docker Spaces need a paid plan (2026) |
| API host | Google Cloud Run | 2M requests, 180,000 vCPU-s, 360,000 GiB-s / month | Card and prepayment required |
| API host | API host | Railway | $5 trial, then $1 usage / month | Not enough to stay up all month |
| API host | Fly.io | No free allowance for new users | Paid from start |
| Dispatch | **Neon jobs table + HTTP wake** | Inside Neon and Render free tiers | Status, claiming and retries are ours |
| Dispatch | Inngest | 50,000 executions / month | Each step counts |
| Dispatch | Upstash QStash | 1,000 messages / day | Each delivery attempt counts |
| Embeddings | **Voyage AI** | First 200M tokens per account (voyage-4 models) | One-time grant |
| Embeddings | Qdrant Cloud Inference | MiniLM + BM25 free | Weaker model |
| Embeddings | Gemini Embedding | 100 RPM, 1,000 RPD | Free-tier inputs used to improve Google products |
| Tagging LLM | **Groq** | `gpt-oss-120b`: 30 RPM, 1,000 RPD, 200K tokens/day, no card | Limits per organisation |
| Tagging LLM | Gemini API | Free tier on Flash models | Trains on inputs |
| Tagging LLM | Cloudflare Workers AI | 10,000 Neurons / day | Smaller catalogue |
| Parsing | **Xberg on Render** | Open source (MIT), runs inside the free web service | 0.1 CPU and 512 MB: no ML layout/OCR models; one file at a time |
| Parsing | Docling on Modal | Open source | ~1 GB install with PyTorch; needs GBs of RAM — does not fit the no-card budget |
| Parsing | LlamaParse | 10,000 credits / month (~1,000 pages) | Layout modes cost more credits |
| Auth | **WorkOS AuthKit** | Free to 1M MAU; MCP OAuth server | Enterprise SSO billed per connection |
| Auth | Supabase Auth | 50,000 MAU | Tied to a project that pauses |

## Compatibility notes

- **No parsing on Cloudflare Python Workers:** Pyodide/WebAssembly; native packages need wasm builds; no threading or multiprocessing. Native parsers, OCR and DuckDB need real containers (Render).
- **Sleeping API host accepted (D-013):** Render's free service wakes in up to ~1 minute after 15 idle minutes. The first tool call after idle may be slow or time out in some harnesses; retry, or move to a paid instance if it hurts.
- **No BM25 on a third-party Postgres extension on a free host:** Neon retired ParadeDB `pg_search` on 2026-09-21 in favour of `lakebase_text`. BM25 stays in Qdrant; Postgres does exact/regex/fuzzy via `pg_trgm`.
- **No Supabase catalog on free tier:** pauses after 7 idle days.
- **No private documents on free tiers that train on inputs** (unpaid Gemini API). Groq is used for tagging.
- **Co-locate** everything in US East (D-012): Render Virginia, with Neon, Qdrant and B2 in US East too.

## Limits to watch and upgrade path

| Service | First limit | In practice | Upgrade |
| --- | --- | --- | --- |
| Groq | 200K tokens/day | ~50–100 files/day tagged (estimate) | Developer tier |
| Voyage AI | 200M one-time tokens | Ample for initial ingestion | Pay per token or Qdrant MiniLM |
| Neon | 1 GB/project | Keep large parsed JSON in B2 | Launch plan |
| Qdrant | 1 GB RAM | ~1M 768-d vectors per Qdrant's sizing | Standard tier |
| LlamaParse | 10,000 credits/month (~1,000 pages) | Fallback pages only | Paid credits |
| Render | 0.1 CPU, 512 MB; 750 h/month shared by all free services | API + worker, both sleeping when idle | Starter instance |
| B2 | 10 GB; daily download/API-call caps | Raw + parsed copies | Add a card; pay per GB |
| WorkOS | 1M MAU | Not a practical limit | $2,500 per extra million |

## Sources

[B2 pricing](https://www.backblaze.com/cloud-storage/pricing) · [R2 pricing](https://developers.cloudflare.com/r2/pricing/) · [Neon free plan](https://neon.com/faqs/free-plan-limits-and-quotas) · [Qdrant clusters](https://qdrant.tech/documentation/cloud/create-cluster/) · [Qdrant Cloud Inference](https://qdrant.tech/cloud-inference/) · [Render free tier](https://render.com/docs/free) · [Render deploy hooks](https://render.com/docs/deploy-hooks) · [Voyage pricing](https://docs.voyageai.com/docs/pricing) · [Groq rate limits](https://console.groq.com/docs/rate-limits) · [WorkOS pricing](https://workos.com/pricing) · [WorkOS MCP auth](https://workos.com/docs/authkit/mcp/authorization) · [Neon pg_search migration](https://neon.com/docs/extensions/migrate-pg-search-to-lakebase-text) · [Gemini API terms](https://ai.google.dev/gemini-api/terms_preview) · [LlamaIndex pricing](https://www.llamaindex.ai/pricing)
