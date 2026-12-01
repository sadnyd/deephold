# Phase 4 — Parse and read exact text

Status: **done — gate go to Phase 5 (D-039, 2026-12-01)**.

## Goal

Every uploaded file is parsed into units (pages, slides, sheets, sections) and blocks (headings,
paragraphs, list items, tables, speaker notes, captions, code) with stable locators, and an agent
can open a file's outline and read exact text by locator (plan.md Phase 4).

## What was built

| Piece | Where | Decision |
| --- | --- | --- |
| Locator `d_…@v/unit/b:N#start-end` | `shared/locator.py` | D-036 |
| `units` / `blocks` tables; backfill of parse jobs | `migrations/versions/0003_parsed.py` | D-036 |
| Stage 2 on the worker: Xberg 1.5.4, OCR/ML off; size, unit, row and time caps; hash re-check; parsed JSON (gzip) to B2 `parsed/` first, then rows replaced in one transaction | `workers/stage2.py`, `workers/jobs.py` | D-014, D-036 |
| PowerPoint sections read from `presentation.xml` (Xberg does not report them); speaker notes as `notes` blocks | `workers/stage2.py` | D-036 |
| Encrypted files and unparsed types stay at `metadata_extracted`; bytes Xberg rejects fail at once | `workers/jobs.py` | D-037 |
| LlamaParse v2 fallback: blank PDF pages and unreadable PDFs (≤ 100 pages); credits reserved in `llamaparse_usage`, stop at 80 % of the month; failures leave pages `ocr_skipped` | `workers/llamaparse.py`, `migrations/versions/0004_llamaparse_usage.py` | D-038 |
| MCP `read(locator, expand, window, max_tokens, cursor)`; `get_file` outline | `shared/parsed.py`, `api/file_tools.py` | D-036 |
| `POST /internal/reprocess` (internal token) | `shared/reprocess.py`, `api/main.py` | D-038 |
| Deduplicated copies read through to their source; stage results propagate to copies | `shared/parsed.py`, `workers/jobs.py` | D-036 |
| Phase 3 exit test accepts statuses past stage 1 | `tests/exit/test_phase_3.py` | D-037 |
| Phase 4 exit test | `tests/exit/test_phase_4.py` | — |

## How to verify

- Exit tests: run the `exit-tests` workflow on `main` (all of `tests/exit`, no skips allowed).
- Through MCP (any signed-in agent): `get_file("d_3576d78c171b5639")` shows the deck outline;
  `read("d_3576d78c171b5639@1/slide:7")` returns slide 7 with its notes;
  `read("d_bdaee518058a851f@1/page:40/b:2", expand="section", max_tokens=300)` then the same call
  with `cursor=<next_cursor>` pages through a long section.
- Unit tests: `uv run --all-groups pytest tests/unit` (257 tests, no network).

## Results

**Exit test, 3 in a row from `phase-4-exit` against dev** (all 16 exit tests, Phases 1–4):
46695383150 (1 min 52 s incl. worker cold start), 46695864911 (1 min 2 s), 46696190058 (41 s).
**On `main` after merge:** 46697161885, 46697179847 green.

**Sample set** (19 user files, non-confidential): all reach `parsed`.

| Check | Result |
| --- | --- |
| Units vs stage-1 counts | 56-page report → 56 pages; 10-slide deck → 10 slides; sheets and sections as expected |
| Deck | titles, bullets, a table and speaker notes per slide; slide 7 exact |
| DOCX / MD / TXT / CSV / XLSX | headings with levels, lists, tables, code; sheets split at 50 rows with the header repeated |
| Scans (invoice, phone-photo notes) | OCR'd by LlamaParse `cost_effective`: invoice table and meeting-notes headings, list and table exact |
| Hindi PDF | readable Devanagari, but layout flaws: section numbers split from their headings ("1." then "उद्देश्य"), the table ordered before the title, stray spaces inside some words ("कंप नी"), three bullets merged into one paragraph. The Hindi DOCX has none of these |

### Agent part (MCP, 2026-12-01, allowlisted writer from Claude Code)

On the user's samples: deck outline (10 slides, titles, locators) → `read` slide 7 (title, five
bullets, notes, each with a locator) → section expand on page 40 of the 56-page report (starts at
"10.4 Finance – part 4", not the top of the document) → `cursor` continues at block 4 with no
repeats → both scans return OCR text after the fallback.

### Quota used (estimate)

| Service | Use in Phase 4 |
| --- | --- |
| LlamaParse | ≈ 100–150 credits of 10,000 (≈ 1–1.5 %): 3 sample scan pages, re-queued older exit-test scans, ≈ 7 exit runs × 4 pages × 3 credits. Ongoing: ≈ 12 credits per exit run (Phase 3's blank 3-page `scan.pdf` + Phase 4's scan) → ≈ 360/month with the daily run. Exact figure: `llamaparse_usage` table or the LlamaCloud dashboard |
| Neon | two new tables; parsed text of 19 samples + exit runs is well under 5 MB |
| B2 | one `parsed.json.gz` per version (0.2–15 KB for the samples) |
| Render worker | Xberg adds ≈ 134 MB installed; peak RSS 49–58 MB in the spike; parse of the 56-page report < 0.3 s locally |

## Gate review (2026-12-01)

**Reviews during the phase:** two fresh-agent T3 reviews (stage 2 + read; LlamaParse + reprocess).
Every critical/important finding was fixed before merge: Phase 3 exit test vs the new pipeline,
`read` paging, section fallback, dedup copy status, row-cap truncation, job lease vs LlamaParse
time, stale jobs after reprocess, `target_pages` billing, reprocess race.

**Gate verification:** see the end of this file.

**Risks and open items**
- Xberg on some PDFs (Hindi sample): reading order and heading/number splits. Text is complete,
  structure is not. Phase 5 evals will show whether retrieval suffers; LlamaParse for such files
  is the "unstructured layout" routing deferred by D-036.
- Blank pages in normal PDFs also go to LlamaParse (D-038); a document with many intentional blank
  pages spends credits for nothing (capped at 100 pages per file).
- Retries can re-reserve LlamaParse credits (≤ 3× per file).
- Old versions' blocks stay in Neon (0.5 GB free tier); pruning is not built.

**Gate decisions (plan.md "After 4") — approved by the user as proposed (D-039)**
1. Xberg quality on our samples: good on DOCX, PPTX, XLSX, CSV, MD, TXT and English PDFs; layout flaws on the Hindi PDF. Proposed: keep Xberg as primary; revisit with Phase 5 evals.
2. LlamaParse share of pages vs its free credits: 3 of ≈ 120 sample pages (2.5 %); ≈ 1–1.5 % of the month's credits used. Proposed: keep `cost_effective`, no change.
3. Parsing in the API service or its own (D-014): it runs in the worker service (D-015), not the API; memory headroom is large. Proposed: keep it in the worker.

## Gate verification (fresh agent, 2026-12-01)

| Check | Result |
| --- | --- |
| Checklist vs code (stage 2, caps, locators, tables, LlamaParse, outline/read, reprocess) | PASS |
| Cloud exit tests: 5 newest runs green, 16 run / 0 skipped, Phases 0–4 incl. 2 on `main` | PASS |
| Unit tests (257), ruff, ruff format, mypy | PASS |
| No secrets in the Phase 4 diff; logs carry no document text or secrets | PASS |
| D-036–D-038 recorded; locator in design.md matches the code | PASS (doc gaps it listed are closed in this change) |
| Phase 3 exit test edit keeps its intent (D-037) | PASS |

