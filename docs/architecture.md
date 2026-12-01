# Deephold — Cloud Architecture and Free-Tier Stack

> Repo copy of the living doc: https://claude.ai/artifact/SaKHBqMTuopFXJasDQQjHi
> Last synced: 2026-12-01. Free-tier figures were checked in late 2026 and change often; re-check before relying on a quota.

## Recommended stack

Eight core managed services plus one optional parser, each with a permanent free tier or monthly free credits, each doing one job.

| Layer | Choice | Why |
| --- | --- | --- |
| Blob storage | Cloudflare R2 | S3 API, largest free storage, no egress fees |
| Catalog and metadata | Neon Postgres | Scales to zero instead of pausing; `pg_trgm` for fuzzy, regex, exact |
| Dense, sparse and BM25 search | Qdrant Cloud | Dense vectors + server-side BM25 sparse + payload filters in one engine |
| Ingestion workers | Modal | Any Python library in containers; `spawn` + retries, no separate queue |
| Upload API and MCP server | Google Cloud Run | One container, scales to zero, always-free request tier |
| Agent auth (OAuth for MCP) | WorkOS AuthKit | Spec-compatible OAuth authorization server for MCP |
| Embeddings | Voyage AI (`voyage-4-lite`) | Large free token grant; Qdrant's free MiniLM is the fallback |
| Tagging LLM | Groq (`gpt-oss-120b`) | Free tier, no card; avoids free tiers that train on inputs |
| Hard-to-parse PDFs (optional) | LlamaParse | Monthly free credits for scans and complex layouts |

**Key decisions:** BM25 lives in Qdrant, not a Postgres extension (see compatibility notes). Job dispatch uses Modal `spawn` and retries; ingestion status lives in the Neon catalog.

## Constraints

- **Cloud only.** No local Docker or self-hosted servers. Every component is managed or serverless.
- **Free tier first.** Permanent free tiers or recurring credits; no expiring trials.
- **Compatible platforms.** S3-compatible storage, standard Postgres, Python containers, official MCP SDK.
- **Portable.** Every choice has a paid or self-hosted path with the same API.

## Deployment architecture

![Cloud deployment](img/cloud-deployment.png)

- **Upload:** API writes a catalog row in Neon, returns a presigned R2 URL, then spawns a Modal job.
- **Ingestion:** Modal reads the raw file, writes parsed output to R2, updates status and metadata in Neon, upserts vectors into Qdrant; calls Voyage, Groq and (optionally) LlamaParse.
- **Query:** agents sign in through AuthKit, call `/mcp` with a bearer token; the server reads Neon (files, filters), Qdrant (ranked search) and R2 (exact text).

## Free-tier comparison by layer (chosen option first)

| Layer | Service | Free allowance | Catch |
| --- | --- | --- | --- |
| Blob | **Cloudflare R2** | 10 GB-month, 1M write ops, 10M read ops / month, free egress | Standard storage only |
| Blob | Supabase Storage | 1 GB, 5 GB egress | Project pauses after a week idle |
| Blob | Neon Object Storage | 5 GB per project | Beta |
| Postgres | **Neon** | 100 projects; per project 1 GB storage, 100 CU-hours/month; scale to zero after 5 min; no card | Writes that grow storage fail past 1 GB |
| Postgres | Supabase | 500 MB, 2 active projects | Auto-pauses after 7 days without DB requests |
| Search | **Qdrant Cloud** | 1 node, 0.5 vCPU, 1 GB RAM, 4 GB disk; free BM25 + MiniLM inference | SPLADE inference is paid |
| Search | Pinecone Starter | 2 GB, 2M write units, 1M read units / month | One project; AWS us-east-1 only |
| Search | Neon Lakebase Search | BM25 + vector extensions in Postgres | Shares 1 GB cap; quickstart needs prepaid AI Gateway credits |
| Workers | **Modal** | $30 compute credits / month, 100 containers, 10 GPU concurrency | Limited web endpoints, crons; 1-day logs |
| API host | **Google Cloud Run** | 2M requests, 180,000 vCPU-s, 360,000 GiB-s / month | Billing account with card required |
| API host | Render | 512 MB, 750 instance hours / month | Sleeps after 15 idle min, ~1 min wake |
| API host | Railway | $5 trial, then $1 usage / month | Not enough to stay up all month |
| API host | Fly.io | No free allowance for new users | Paid from start |
| Dispatch | **Modal spawn + retries** | Included in Modal credits | Status tracking is ours |
| Dispatch | Inngest | 50,000 executions / month | Each step counts |
| Dispatch | Upstash QStash | 1,000 messages / day | Each delivery attempt counts |
| Embeddings | **Voyage AI** | First 200M tokens per account (voyage-4 models) | One-time grant |
| Embeddings | Qdrant Cloud Inference | MiniLM + BM25 free | Weaker model |
| Embeddings | Gemini Embedding | 100 RPM, 1,000 RPD | Free-tier inputs used to improve Google products |
| Tagging LLM | **Groq** | `gpt-oss-120b`: 30 RPM, 1,000 RPD, 200K tokens/day, no card | Limits per organisation |
| Tagging LLM | Gemini API | Free tier on Flash models | Trains on inputs |
| Tagging LLM | Cloudflare Workers AI | 10,000 Neurons / day | Smaller catalogue |
| Parsing | **Docling on Modal** | Open source, inside Modal credits | CPU-heavy on big scans |
| Parsing | LlamaParse | 10,000 credits / month (~1,000 pages) | Layout modes cost more credits |
| Auth | **WorkOS AuthKit** | Free to 1M MAU; MCP OAuth server | Enterprise SSO billed per connection |
| Auth | Supabase Auth | 50,000 MAU | Tied to a project that pauses |

## Compatibility notes

- **No parsing on Cloudflare Python Workers:** Pyodide/WebAssembly; native packages need wasm builds; no threading or multiprocessing. Docling, OCR and DuckDB need real containers (Modal).
- **No sleeping hosts for MCP:** Render's ~1 minute wake exceeds many harness tool timeouts.
- **No BM25 on a third-party Postgres extension on a free host:** Neon retired ParadeDB `pg_search` on 2026-09-21 in favour of `lakebase_text`. BM25 stays in Qdrant; Postgres does exact/regex/fuzzy via `pg_trgm`.
- **No Supabase catalog on free tier:** pauses after 7 idle days.
- **No private documents on free tiers that train on inputs** (unpaid Gemini API). Groq is used for tagging.
- **Co-locate** Qdrant and Cloud Run in the same cloud/region where possible.

## Limits to watch and upgrade path

| Service | First limit | In practice | Upgrade |
| --- | --- | --- | --- |
| Groq | 200K tokens/day | ~50–100 files/day tagged (estimate) | Developer tier |
| Voyage AI | 200M one-time tokens | Ample for initial ingestion | Pay per token or Qdrant MiniLM |
| Neon | 1 GB/project | Keep large parsed JSON in R2 | Launch plan |
| Qdrant | 1 GB RAM | ~1M 768-d vectors per Qdrant's sizing | Standard tier |
| Modal | $30 credits/month | CPU parsing for modest volume | Pay as you go |
| R2 | 10 GB | Raw + parsed copies | $0.015/GB-month |
| Cloud Run | 180,000 vCPU-s/month | Ample; avoid min instances | Pay per use |
| WorkOS | 1M MAU | Not a practical limit | $2,500 per extra million |

## Sources

[R2 pricing](https://developers.cloudflare.com/r2/pricing/) · [Neon free plan](https://neon.com/faqs/free-plan-limits-and-quotas) · [Qdrant clusters](https://qdrant.tech/documentation/cloud/create-cluster/) · [Qdrant Cloud Inference](https://qdrant.tech/cloud-inference/) · [Cloud Run pricing](https://cloud.google.com/run/pricing) · [Voyage pricing](https://docs.voyageai.com/docs/pricing) · [Groq rate limits](https://console.groq.com/docs/rate-limits) · [WorkOS pricing](https://workos.com/pricing) · [WorkOS MCP auth](https://workos.com/docs/authkit/mcp/authorization) · [Modal pricing](https://modal.com/pricing) · [Neon pg_search migration](https://neon.com/docs/extensions/migrate-pg-search-to-lakebase-text) · [Gemini API terms](https://ai.google.dev/gemini-api/terms_preview) · [LlamaIndex pricing](https://www.llamaindex.ai/pricing)
