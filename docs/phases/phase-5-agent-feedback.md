# Phase 5 — agent feedback on the MCP tools (2026-12-02)

An agent used the deployed dev MCP server on the sample library and reported ten gaps. Each one
was checked against the code on `docs-refresh` (c8fe435). This file records what is true, what is
already planned, and what needs a decision. Nothing here is built yet.

## Verdicts

| # | Reported gap | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | `read` on a hit returns only its first block | **Confirmed (bug in the hit contract).** `read` already has `expand=section\|unit\|doc` and `window`, but a hit's locator points at `b:{block_from}` only, while `blocks` says `[from, to]`, and `read` defaults to `expand=block` | `shared/search.py` `_vector_hits` (`loc = …/b:{block_from}`); `api/file_tools.py` `read` default |
| 2 | `level=file` returns every file, with filename snippets and close scores | **Confirmed.** Dense search always returns the top N, there is no default cutoff, and the file-level snippet is the title or name, not matching text | `semantic()` has `min_score` only as an opt-in; `_vector_hits` file branch uses `title or name` |
| 3 | No filter by kind, language or upload date | **Confirmed.** `Scope` has `paths`, `filename`, `doc_ids`, `types`, `status` only. Kind/tags/period are planned (Phase 6). **Language** is already detected in stage 1 and shown by `get_file`, but not filterable. Upload/modified date ranges are not in the plan | `shared/models.py` `Scope`; `workers/stage1.py` `detect_language` |
| 4 | Cross-language search is weak | **Confirmed.** BM25 is `qdrant/bm25` (English tokenisation and stop words), so an English query cannot match Hindi text; only the dense side (Voyage, multilingual) can | `shared/vectors.py` `BM25_MODEL` |
| 5 | No way to prove a search found everything | **Confirmed, and worse than reported.** No total count, and paging stops at offset 100 (`MAX_OFFSET`), so at most ~150 hits per query are reachable. `level=file` for exact/regex returns one row per file with no match count | `shared/search.py` `MAX_OFFSET`, `SearchResult` |
| 6 | Downloads need a shell; no batch or zip | **Confirmed, by design (D-042).** Link valid 10 minutes, one file per call | `shared/downloads.py` `DOWNLOAD_TTL_S = 600` |
| 7 | No PII or sensitivity detection | **Confirmed; not in the plan.** Phase 6 tagging could carry it | `docs/design.md` metadata table |
| 8 | No calculation over spreadsheets; formulas unclear | **Calculation: planned** (`describe_tables`, `query_table`, Phase 7). **Formulas: not verified** — need a check whether Xberg keeps cached values or drops formula cells (the blank "Reorder?" column) | `docs/plan.md` Phase 7 |
| 9 | Nothing says who can access a file | **Partly inaccurate.** Since D-043 every workspace is private to one user and there is no sharing, so the answer is always "only you". Per-file/section permissions are Phase 9 (D-009, open). Cheap win: say so in `get_file` | D-043, D-009 |
| 10 | Copies and versions are not linked; no diff | **Linking: planned** (`similar_files` Phase 6, `find_related` Phase 7). **Version diff, move/rename, duplicate clean-up: not in the plan** | `docs/design.md` tools table |

Also noted by the agent: an OCR'd image can't be checked against the original. `download_file` does
return the original bytes, but an agent without a shell or image input can't use them (same root
cause as #6).

## Fix plan

Rule: current phase only (AGENTS.md §3.1). Group A is inside Phase 5's surface (search and read)
and can land before the gate. Groups B and C wait for the phases or gate decisions named.

### A. Fix in Phase 5, before the gate

| Item | Change | Tier | Done when |
| --- | --- | --- | --- |
| A1 (#1) [#18](https://github.com/sadnyd/deephold/issues/18) | Make a hit readable in one call: either a block-range locator (`…/b:4-5`, additive grammar in `Locator`) or a `read` hint on each hit (`expand`/`window` that covers the chunk). Update the `read` and search tool descriptions to say "pass the hit's locator to read the whole passage" | T3 (locator contract) | Unit test: reading any hit's locator returns every block in `blocks`; Phase 4 and 5 exit tests green |
| A2 (#2) [#19](https://github.com/sadnyd/deephold/issues/19) | File-level hits: snippet from the best-matching chunk instead of the title; add a default relative cutoff (drop files far below the top fused score) or document `min_score` values that work; report `scores` so the gap is visible | T3 (ranking) | Golden set recall@5 unchanged or better; a `level=file` query on an unrelated word returns fewer files than the library holds |
| A3 (#5) [#20](https://github.com/sadnyd/deephold/issues/20) | Completeness: for `exact`/`phrase`/`regex` (Postgres) return `total_hits` and `total_files`, plus a per-file `matches` count at `level=file`; return `exhaustive: true` when every match fits. Raise or remove `MAX_OFFSET` for Postgres modes. BM25/dense stay ranked, documented as "not exhaustive" | T2 | Exit test: a regex over a known ID returns the exact count across the exit-test files |
| A4 (#9) [#21](https://github.com/sadnyd/deephold/issues/21) | `get_file` and `ping` state the access model in one field (`access: "private workspace, owner only"`) | T1 | Shown in the tool output |
| A5 (#8) [#22](https://github.com/sadnyd/deephold/issues/22) | Check formula handling on the sales sample: cached values present, blank, or dropped? Record the result; fix only if it is a parser setting | T2 | Note in this file with the answer |

### B. Already planned — keep, add acceptance checks

| Item | Phase | Add to its checklist |
| --- | --- | --- |
| Document kind, tags, period in `scope` (#3) | 6 | Exit check: "all policies" finds the Hindi policy too |
| `similar_files`, `find_related` versions/duplicates (#10) | 6, 7 | PDF and DOCX of the same policy are linked |
| `describe_tables`, `query_table` (#8) | 7 | A cross-sheet "below reorder level" query |
| Per-file permissions (#9) | 9 (D-009) | — |

### C. Not in the plan — decide at the Phase 5 gate

| Item | Suggested phase | Note |
| --- | --- | --- |
| `language` in `scope` (#3, #4) [#23](https://github.com/sadnyd/deephold/issues/23) | 6 | Data already exists from stage 1; additive `Scope` field needs a migration note |
| Upload/modified date range in `scope` (#3) [#24](https://github.com/sadnyd/deephold/issues/24) | 6 | Fits with the planned `period` filter |
| Cross-language keyword search (#4) [#25](https://github.com/sadnyd/deephold/issues/25) | 6 | English summary or translated title per file (Phase 6 LLM pass) indexed for BM25; or per-language BM25 |
| Sensitivity / PII flags (#7) [#26](https://github.com/sadnyd/deephold/issues/26) | 6 | Rules (ID patterns, emails, phone numbers) + taxonomy field `sensitivity`; filterable |
| Batch download / zip (#6) [#27](https://github.com/sadnyd/deephold/issues/27) | 7 or 9 | A worker job that zips to B2 and returns one link |
| Version diff (#10) [#28](https://github.com/sadnyd/deephold/issues/28) | 8 | Block-level diff between two versions with locators |
| Move/rename (#10) [#29](https://github.com/sadnyd/deephold/issues/29) | 8 | Path change without a new version; keeps doc_id |

## Status

- [ ] User approves this split (A now, B/C at the gate)
- [x] GitHub issues raised for A1–A5 and C (#18–#29, 2026-12-02)
- [x] A1 (#18) built: block-range locators, D-044 (unit tests green; exit check added, not yet run in CI)
- [x] A2 (#19) built: dense floor + best-passage snippets, D-045 (unit tests green; exit check added)
- [ ] A3–A5 built and the Phase 5 exit test green 3 runs in a row
