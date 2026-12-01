# Phase 4 design — locators, units, blocks, parsed JSON (for approval)

Status: **approved 2026-12-01 with `b:N` block ids (D-036)**.
Covers plan.md Phase 4 items 1–5 and design.md §Data model. Where this differs from design.md it is
marked **Δ**; on approval design.md is updated and the decision recorded as D-036.

## 1. Locator

A locator addresses one block (or a span inside it) in one version of one file. It is a Pydantic model
in `shared/locator.py` with a canonical string form; tools accept either and always return both.

```json
{ "doc_id": "d_3576d78c171b5639", "version": 1, "unit": "slide:7", "block": "b:3",
  "char_range": [0, 120],
  "path": "/q3_2026_business_review.pptx", "section": "Results > Revenue" }
```

String form: `d_3576d78c171b5639@1/slide:7/b:3#0-120`. Parts after the unit are optional:
`d_…@1/slide:7` addresses a whole unit, `d_…@1` the whole version.

| Field | Meaning | Identity? |
| --- | --- | --- |
| `doc_id`, `version` | File and version. Always pinned, so a locator never silently moves to newer text | yes |
| `unit` | `page:N` (PDF, 1-based) · `slide:N` (PPTX) · `sheet:N` (XLSX/XLS/CSV, 1-based sheet index; name is a label) · `section:N` (DOCX, MD, TXT, JSON: N-th top-level section, `section:0` = text before the first heading) | yes |
| `block` | `b:N` — N-th block inside the unit, 1-based, in reading order | yes |
| `char_range` | `[start, end)` in Python code points within the block text | yes |
| `path`, `section` | Display labels only (path at that version; heading trail `A > B`). Ignored on input | no |

**Δ block ids:** design.md shows `p:2` (typed ordinal). Proposed: one ordinal `b:N` across all block
kinds, with the kind returned beside it. Why: a single reading order, no ambiguity when a paragraph
turns into a list item on reprocess, speaker notes and tables slot in naturally. Alternative kept
open: typed ids (`p:2`, `t:1`, `n:1`).

**Stability:** identifiers are deterministic for the same bytes + same parser version. A reprocess
with a newer parser may renumber blocks; versions are immutable, so only reprocessing changes them, and
reprocess records the parser version on every unit (stale-evidence handling is a Phase 8 concern).

## 2. Units and blocks (Neon) — migration `0003_parsed`

```sql
CREATE TABLE units (
  doc_id text NOT NULL, version integer NOT NULL,
  ord integer NOT NULL,              -- 1..n in document order
  unit_id text NOT NULL,             -- 'slide:7'
  kind text NOT NULL CHECK (kind IN ('page','slide','sheet','section')),
  title text,                        -- slide title / sheet name / heading text
  section_label text,                -- heading trail at unit start
  block_count integer NOT NULL, char_count integer NOT NULL, token_estimate integer NOT NULL,
  parser text NOT NULL,              -- 'xberg@1.5.4' | 'llamaparse@<mode>'
  ocr boolean NOT NULL DEFAULT false,
  meta jsonb NOT NULL DEFAULT '{}',  -- e.g. sheet_name, row_range, is_blank, ppt_section
  PRIMARY KEY (doc_id, version, ord),
  UNIQUE (doc_id, version, unit_id),
  FOREIGN KEY (doc_id, version) REFERENCES document_versions (doc_id, version)
);

CREATE TABLE blocks (
  doc_id text NOT NULL, version integer NOT NULL, unit_ord integer NOT NULL,
  block_no integer NOT NULL,         -- the N in b:N
  seq integer NOT NULL,              -- global reading order across the version (for windows/sections)
  kind text NOT NULL CHECK (kind IN ('heading','paragraph','list_item','table','notes','caption','code')),
  level smallint,                    -- heading level 1..6
  section_seq integer,               -- seq of the governing heading block (NULL before the first)
  section_label text,                -- 'Results > Revenue'
  text text NOT NULL,                -- exact text; tables as Markdown
  cells jsonb,                       -- tables only: {"header":[...], "rows":[[...]], "row_range":[a,b]}
  token_estimate integer NOT NULL,
  PRIMARY KEY (doc_id, version, unit_ord, block_no),
  UNIQUE (doc_id, version, seq),
  FOREIGN KEY (doc_id, version, unit_ord) REFERENCES units (doc_id, version, ord)
);
```

Additive only (two new tables). Text lives in Neon so `read` is one indexed query; Neon free tier is
0.5 GB — estimate ~150 KB per 50-page PDF, i.e. ~3,000 such files before it matters (noted in PROGRESS
quota line; blocks of old versions can be pruned later and rebuilt from B2).

**Per-format mapping** (from the Xberg spike):

| Format | Unit | Blocks |
| --- | --- | --- |
| PDF | `page:N` | headings (with level), paragraphs, list items, tables, captions |
| PPTX | `slide:N`, title = slide title | text-frame paragraphs; speaker notes last as `notes` |
| XLSX/XLS/CSV | `sheet:N`, title = sheet name | one `table` block per 50 rows, header repeated in `cells`, `row_range` in sheet row numbers |
| DOCX/MD/TXT | `section:N` split at the top heading level present | headings, paragraphs, list items, tables |
| JSON | `section:1` | one `code` block per 4 KB of pretty-printed text |

**Sections across units** (`expand=section`): a heading block opens a section that runs until the next
heading of the same or higher level, crossing page boundaries. For decks with no headings in the text,
the section is the PowerPoint section (`p:sectionLst`) if the deck has one, else the slide alone. Verified on
`q3_2026_business_review.pptx` during the slice before the exit test is written.

## 3. Parsed JSON in B2

`parsed/{workspace}/{doc_id}/v{n}/parsed.json.gz` (under the `dev/` prefix), written **before** the
Neon rows; Neon is rebuildable from it.

```json
{ "schema": 1, "doc_id": "...", "version": 1, "sha256": "...",
  "parser": {"primary": "xberg@1.5.4", "fallback_units": ["page:3"], "fallback": "llamaparse@cost_effective"},
  "units": [ { "unit_id": "page:1", "kind": "page", "title": null, "meta": {},
               "blocks": [ {"block_no": 1, "kind": "heading", "level": 1, "text": "...", "cells": null} ] } ] }
```

## 4. Stage 2 job (`workers/stage2.py`, stage key `(doc_id, version, 'parse')`)

1. Stage 1 enqueues `parse` on success. Skip types we do not parse (images, HTML — D-023) → stay `metadata_extracted`, no error.
2. Download raw bytes; **re-check SHA-256** against the catalog (Phase 3 review follow-up). Mismatch → `failed`, no retry.
3. Caps: 50 MB file, 120 s Xberg timeout, 500 pages / 200 slides / 20 sheets × 10,000 rows; over cap → `failed` with a clear reason.
4. Xberg (OCR off) → units/blocks. Units that come back blank on a file flagged `needs_ocr`, or the whole file on Xberg error/timeout → LlamaParse for those pages only.
5. LlamaParse guard: max 100 pages per file and a monthly page counter in Neon (stop at 80 % of the free 10k credits); over budget → keep the Xberg result, mark units `meta.ocr_skipped=budget`, status still `parsed`.
6. Write parsed JSON to B2, then in one transaction: delete existing rows for (doc_id, version), insert units + blocks, set status `parsed`. Idempotent and safe to retry.
7. Dedup copies (`dedup_of`) are never parsed: `read`/outline resolve to the source's rows, and when the source finishes (or fails) a stage the same status is set on its copies.

As built (D-038): every PDF page Xberg reports blank goes to LlamaParse (v2 API, tier
`LLAMAPARSE_TIER`, default `cost_effective`); failures or an exhausted budget leave the page blank
with `meta.ocr_skipped` and the file still `parsed`.

"Unstructured layouts" (plan item 3) is **deferred to the eval in Phase 5** — no reliable cheap signal
yet; only scans and Xberg errors/timeouts go to LlamaParse now.

## 5. Tools and endpoint

**`get_file` outline** (additive field `outline`): units in order with `unit_id`, title, block count,
token estimate, and headings (`level`, text, locator). Paged by the existing token budget;
`outline_cursor` continues long documents.

**`read(locator, expand="block", window=0, max_tokens=2000)`** — read scope.

| expand | Returns |
| --- | --- |
| `block` | the block (or its `char_range` slice) |
| `section` | every block from the governing heading to the section end, across units |
| `unit` | all blocks of the unit |
| `doc` | the whole version, in order |

`window=k` adds k blocks before and after (by `seq`). Output: a list of `{locator, kind, text}` plus
`truncated`, `next` (the first block not returned) and `next_cursor` when `max_tokens` (cap 20,000)
or the 2,000-row cap is reached; calling again with the same locator and expand plus
`cursor=next_cursor` continues. A block with no governing heading (sheets, headless pages, text before
the first heading) expands `section` to its unit. For slides, `section` is the PowerPoint section
when the deck has sections (read from `presentation.xml`; Xberg does not report them), otherwise
the slide. Soft-deleted
files and versions not yet `parsed` return a clear error with the current status. Text is returned
exactly as stored — no rewriting.

**Reprocess:** `POST /internal/reprocess {doc_id, version?, from_stage}` on the API, behind
`INTERNAL_API_TOKEN`; resets the version to the stage before `from_stage` and enqueues the job. An MCP
reprocess tool is not added (not in the 16-tool surface).

## 6. Exit test (`tests/exit/test_phase_4.py`)

Uploads a generated 10-slide deck (titles, a PowerPoint section, notes) plus a text PDF and a scanned
PDF; waits for `parsed`; via MCP: `get_file` outline → `read(slide:7)` → `read(…, expand="section")` →
asserts the quoted text matches the source byte-for-byte and carries a locator; scanned page has OCR
text (live LlamaParse, counted). Agent part repeats it on the user's `q3_2026_business_review.pptx`.

## 7. Decisions requested

1. Locator shape and string form (§1), including **`b:N` vs typed block ids**.
2. Units/blocks tables with text in Neon (§2).
3. Deck section rule (§2) and deferring "unstructured layout" routing to Phase 5 (§4).
4. LlamaParse budget guard: 100 pages/file, stop at 80 % of monthly credits (§4).
5. Reprocess as an internal endpoint only, no MCP tool (§5).
