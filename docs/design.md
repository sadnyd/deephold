# Deephold — High-Level Design

> Repo copy of the living design doc: https://claude.ai/artifact/2yXp44DkFBPDv8WB7RYiH6
> Last synced: 2026-12-01. If the two differ, raise it in `DECISIONS.md` before changing code.

## Overview and goals

The data layer stores any file once and exposes it to every agent harness (Claude, Codex, Copilot, Cursor and others) through one MCP connector. Its retrieval is precise enough to land on a specific file, page and paragraph.

**Goals**

- **Instant upload.** The raw file lands in blob storage and the user gets an id back immediately. All processing runs in the background.
- **Rich, accurate metadata is the core asset.** Metadata exists at file level and chunk level, built by deterministic rules plus an internal LLM, with source and confidence recorded on every value.
- **Primitives, not answers.** Agents get tools for file listing, filename and fuzzy search, tag search, BM25, sparse and dense vector search, and exact reads. Every search tool takes an optional scope, from the whole repository down to one page, so the agent can discover first and then verify.
- **Model-agnostic.** Nothing depends on the calling LLM. Embedding models and the tagging LLM are internal choices that can change without breaking any agent.

**Non-goals for v1:** composing final answers server-side, and live co-editing of stored files.

## Architecture

The system has two paths that meet only at the indexes. The write path stores the file and hands work to a queue. The read path serves agents through MCP.

![Architecture](img/design-architecture.png)

The Upload API also writes the catalog row at upload time, which is why a file is listable before any worker has run. The `read` tool fetches exact text from the parsed files in blob storage.

## Upload and async ingestion pipeline

Upload writes the raw file to blob storage and returns a document id within about a second. Every later stage runs as a background job.

**Synchronous upload path**

1. The client sends the file through the upload page, REST API or the MCP `upload_file` tool. Large files go straight to blob storage through a presigned multipart URL.
2. The API computes a SHA-256 hash. If that hash already exists in the workspace, the upload becomes a new reference to the existing file and nothing is reprocessed.
3. Raw bytes are written to `raw/{workspace}/{doc_id}/v{n}/{filename}`.
4. A catalog row is created with status `uploaded` and system metadata: name, path, size, MIME type, uploader and upload time.
5. A processing job is queued and the response returns `{doc_id, version, status: "uploaded"}`.

**Asynchronous stages.** Each stage is idempotent, retried on failure, and writes its output before advancing the status.

| # | Stage | What it does | Output | Status after |
| --- | --- | --- | --- | --- |
| 1 | File metadata | Sniffs the real type; reads page, slide and sheet counts, embedded title, author and dates, language; flags encryption or a need for OCR | Catalog fields | `metadata_extracted` |
| 2 | Parse | Structure-preserving parse into units (page, slide, sheet, section) and blocks (paragraph, heading, table, list, figure caption, speaker notes); OCR for scans | Parsed JSON in `parsed/` | `parsed` |
| 3 | Tag | Deterministic rules, then the internal LLM, then reconciliation | File tags and fields with confidence | `tagged` |
| 4 | Chunk | Structure-aware chunks with contextual headers; tables exported as Parquet for SQL | Chunk records, table files | `chunked` |
| 5 | Embed and index | Dense and sparse vectors, BM25 entries, chunk metadata, entity links | Index entries | `indexed` |

**Availability while processing**

- A file is listable and filename-searchable as soon as the upload returns.
- It becomes tag-searchable after `tagged`, and content-searchable after `indexed`.
- Every tool result carries the file's `status`.
- A failed stage sets `failed` with the stage name and error. A reprocess endpoint re-runs from that stage.
- Status changes are published as events (webhook or SSE).

## Metadata extraction and tagging

Deterministic extractors run first; the internal LLM fills only what rules cannot. Every value stores its source (`system`, `rule`, `llm`, `agent` or `user`), a confidence score and the tagger version.

**File-level fields**

| Field | Primary source | Example |
| --- | --- | --- |
| Filename, path, extension, MIME, size, hash | System | `FY25_Budget_v3.xlsx` |
| Title, author, created and modified dates | Embedded file properties | Author: Finance Ops |
| Page, slide and sheet counts; language | Parser | 14 slides, English |
| Document type | Rules (filename patterns, layout), LLM fallback | invoice, contract, deck, report, policy |
| Period covered (calendar or fiscal) | Date regexes on title and headers, then LLM | FY2025 (Apr 2025 to Mar 2026) |
| Entities: organisations, vendors, people, products | NER plus dictionaries, then LLM; normalised to canonical ids | AWS, Microsoft Azure |
| Amounts and currencies | Regex and table parsing | INR 4.05 Cr |
| Domain and topic tags | Controlled taxonomy, LLM assignment | finance, cloud-spend |
| Summary (2 to 3 sentences) | LLM | Used for file-level search |
| User tags | User | q4-review |

**Tagging flow**

1. **Deterministic pass.** Folder rules (`/finance/**` gives `finance`), filename patterns (`INV-\d+` gives `invoice`), regexes for dates, fiscal years, currencies and PO numbers, vendor dictionaries, embedded properties.
2. **LLM pass.** Input: filename, deterministic results, outline, opening text, sampled chunks. Output: JSON constrained to the taxonomy (doc type, domain, period, entities, tags, summary). Tags outside the taxonomy are saved as `proposed`, not applied.
3. **Reconcile.** Rules win on hard facts (dates, ids, amounts). The LLM wins on semantic labels. Disagreements are flagged.
4. **Govern.** Taxonomy keeps synonyms (`opex` = operating expenses). Low-confidence tags go to a review queue, user tags override everything, a taxonomy change triggers re-tagging. Agents can later correct LLM-derived fields through `update_metadata`.

**Chunk-level metadata** inherits file tags and adds: section path, page or slide, block types, entities and dates mentioned, whether it holds a table, numbers it contains.

## Data model

Every searchable piece of text has a stable address, a **locator**. Search tools return locators and `read` accepts them.

**Hierarchy:** Workspace → Collection (folder) → Document → Version → Unit (page, slide, sheet, section) → Block (paragraph, table, row, list, figure) → Chunk (indexed unit, one or more blocks).

```json
{ "doc_id": "d_812", "version": 3, "path": "/finance/FY25_Finance_Review.pptx",
  "unit": "slide:7", "section": "Opex > Cloud", "block": "b:2",
  "char_range": [140, 388] }
```

String form `d_812@3/slide:7/b:2#140-388`. Units: `page:N`, `slide:N`, `sheet:N`, `section:N`; blocks `b:N` in reading order within the unit; `section` and `path` are labels only (D-036, `docs/phases/phase-4-design.md`).

**Chunk record**

```json
{ "chunk_id": "c_55120", "locator": { "...": "as above" },
  "text": "Cloud costs grew 18% to INR 4.2 Cr, including the Azure EA true-up.",
  "context_header": "FY25 Finance Review > Opex > Cloud",
  "block_types": ["paragraph"], "has_table": false,
  "file_tags": ["finance", "cloud-spend"], "chunk_tags": ["cost-growth"],
  "entities": ["ent:azure"], "dates": ["FY2025"], "numbers": ["4.2 Cr", "18%"],
  "period": "FY2025", "tokens": 54,
  "dense_vec": "[...]", "sparse_vec": "{...}", "embed_model": "voyage-4-lite@1" }
```

**Core tables:** `documents`, `document_versions`, `units`, `blocks`, `chunks`, `tags`, `document_tags`, `chunk_tags`, `entities`, `chunk_entities`, `structured_tables`, `ingestion_jobs`, `users`, `user_events`.

**Users and workspaces (D-043):** each user (WorkOS id) has one row in `users` with a role (`writer` / `reader`), a status (`active` / `waiting` / `removed`) and a private `workspace_id`; the owner keeps `default`. Every tool and REST route works in the caller's workspace only, and another workspace's file answers "not found". Admission: the first 5 sign-ins ever are automatic, then manual adds through `/internal/users` (`docs/runbooks/manage-users.md`).

## Indexes

| Index | Built over | Answers | Serves tool |
| --- | --- | --- | --- |
| Catalog | Documents, versions, tags, status | Which files exist, under these tags and dates? | `list_files`, `list_tags`, every scope filter |
| Filename | Trigrams and normalised name tokens | Exact, prefix, glob, regex, fuzzy name matches; near-duplicates | `find_files`, `similar_files` |
| BM25, file level | Title, summary, tags, full text | Which files mention these terms? | `keyword_search(level=file)` |
| BM25, chunk level | Chunk text plus context header | Which paragraphs mention these terms? | `keyword_search(level=chunk)` |
| Sparse vectors | Chunks | Keyword-style matches incl. related terms | `semantic_search(mode=sparse)` |
| Dense vectors | Chunks, plus one summary vector per file | Same meaning, different wording | `semantic_search(mode=dense)` |
| Structured tables | Parquet per table, DuckDB | Sums, filters, group-bys | `describe_tables`, `query_table` |
| Entities and links | Entities, mentions, versions, references | Where else does this appear? | `find_related` |

**Retrieval rules:** filter before ranking (scope as pre-filter inside the index) · hybrid fusion with Reciprocal Rank Fusion, adjustable weights · optional cross-encoder reranker (off by default) · per-method scores (`bm25`, `sparse`, `dense`, `fused`) on every hit.

## Agent tool surface (MCP)

17 tools in three groups (`delete_file` and `restore_file` added in Phase 3, D-029; `download_file` added by D-042). Every search tool takes the same optional `scope`; no scope = whole repository.

```json
{ "paths": ["/finance/**"], "filename": "*invoice*", "doc_ids": ["d_812"],
  "types": ["pdf", "xlsx"], "tags": { "all": ["finance"], "any": ["cloud", "hosting"], "none": ["draft"] },
  "period": { "from": "2025-01-01", "to": "2025-12-31" }, "entities": ["ent:azure"],
  "units": "pages:3-9", "version": "latest", "status": "indexed" }
```

**File tools**

| Tool | Key arguments | Returns |
| --- | --- | --- |
| `list_files` | scope, sort, page_size, cursor, include_deleted | Paginated file cards: id, path, type, tags, period, summary, status |
| `find_files` | query, match = exact \| prefix \| glob \| regex \| fuzzy, scope | Files ranked by name match |
| `similar_files` | doc_id or filename, by = name \| content \| hash | Versions, near-duplicate names, similar summaries |
| `list_tags` | prefix, with_counts | Taxonomy tags and synonyms |
| `get_file` | doc_id | Metadata, tags with confidence, status, outline with locators |
| `download_file` | doc_id, version | Short-lived link to the original bytes, with name, size, type, SHA-256 (D-042) |

**Content tools**

| Tool | Key arguments | Returns |
| --- | --- | --- |
| `keyword_search` | query, level = file \| chunk, mode = bm25 \| exact \| phrase \| regex, scope, top_k, cursor | Hits with locator, snippet, BM25 score |
| `semantic_search` | query, mode = dense \| sparse \| hybrid, level, scope, top_k, min_score, weights | Hits with locator, snippet, per-method and fused scores |
| `read` | locator, expand = block \| section \| unit \| doc, window, max_tokens, cursor | Exact text, a locator per block; `next_cursor` continues a truncated read |
| `describe_tables` | scope | Table names, columns, types, row counts, source locator |
| `query_table` | sql (read-only), max_rows | Rows plus source locator |
| `find_related` | locator, doc_id or entity; relation = mentions \| versions \| references \| duplicates | Linked files and chunks |
| `upload_file` | file or URL, path, tags | doc_id and status (write scope only) |
| `delete_file` | doc_id | Soft delete: hidden from listing and search, versions and bytes kept (write scope only) |
| `restore_file` | doc_id | Undo a soft delete; refused if a live file now holds the path (write scope only) |

**Result contract:** every hit carries locator, snippet, file metadata (path, tags, period, version, status) and scores; cursor pagination; per-call token budget.

**Metadata tools (agent write-back)**

| Tool | Key arguments | Returns |
| --- | --- | --- |
| `update_metadata` | target, changes [{field, op = set \| add \| remove, value}], reason, evidence [locators], if_revision, mode = apply \| propose | Per change: `applied`, `queued_for_review` or `rejected` + reason; new revision |
| `metadata_history` | doc_id or locator, field | Every value with source, agent, reason, evidence, time; `revert` by revision |

| Field group | Agent can | Why |
| --- | --- | --- |
| Document type, domain/topic tags, entities, summary, chunk tags | Set, add, remove | LLM-derived |
| Period covered | Set, only if current value came from the LLM | Rule-derived dates are hard facts |
| Custom fields from the registry | Set, add | Record features the pipeline misses |
| System fields, embedded properties | Nothing | Owned by the system |
| Rule-derived hard facts | Propose only, always reviewed | Needs a human check |
| User tags | Nothing | User intent wins |

**Limits:** `metadata:write` scope required · evidence locator in the same file, value must appear in cited block for entities/amounts/dates · taxonomy enforced, new tags `proposed` · max 20 changes per call, 600-char summary, 10 new tags per file per day, per-agent rate limit · soft removal only · `if_revision` concurrency · per-workspace auto-apply vs propose · new custom fields need admin approval.

**Precedence:** user > rules > agent (with evidence) > internal LLM. Re-runs keep agent/user edits; edits whose evidence disappears in a new version are flagged `stale`. Only a changed summary triggers re-embedding. Every change is audited and revertible.

## Retrieval walkthrough: "What did we spend on cloud last year?"

1. `list_tags(prefix="cloud")` → `cloud-spend` (+ synonyms).
2. `list_files(scope={tags:{all:["finance"], any:["cloud-spend"]}, period:2025})` → budget, review deck, invoices, Azure contract.
3. `similar_files("FY25_Budget_v3.xlsx", by=name)` → keep `v3`.
4. `semantic_search("cloud infrastructure spend", mode=hybrid, scope=...)` → review deck slide 7, budget Opex sheet.
5. `describe_tables` + `query_table("SELECT SUM(actual) ...")` → INR 4.05 Cr.
6. `read(slide:7, expand=section)` → footnote "includes Azure EA true-up"; `keyword_search("true-up", mode=exact, scope={filename:"*Azure*"})` → contract p.4 ¶2, INR 15 L.
7. Answer INR 4.2 Cr with citations to all three sources.

## Cross-cutting concerns

- **Versioning:** re-upload to same path = new version; search defaults to `latest`.
- **Reprocessing:** outputs record parser/tagger/embedder versions; a change triggers background re-index from raw blobs.
- **Access control:** workspaces isolate data — one private workspace per user (D-043); OAuth (WorkOS AuthKit); permission filters added server-side to every query.
- **Audit:** every tool call logged with agent, query, scope, locators returned.
- **Observability:** queue depth, time per stage, failure rate per file type, tool latency.
- **Evaluation:** golden question set with known locators; recall@k per mode; tag accuracy sampling; re-run on any model/parser change.

## Open questions and decisions

- Open: should the layer flag contradictions between files itself?
- Open: permissions per file only, or down to sections?
- Decided: period tags use an April–March fiscal year by default, configurable per workspace.
