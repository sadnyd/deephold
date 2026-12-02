# Query Catalogue — simple company queries and how the layer answers them

Purpose: check that the proposed tools can answer the everyday questions employees ask of company
documents, and seed the Phase 5 golden evaluation set. Complex analytical queries are out of scope for now.

**Refined question:** What simple questions do employees usually ask of company documents, which file
types hold the answers, and can the data layer answer each one with its MCP tools? For each, which
tools would an agent call, from which phase, and where are the gaps?

## File types companies store

| Category | Formats | Examples | Covered by plan? |
| --- | --- | --- | --- |
| Documents | PDF, DOCX, TXT, MD | Policies, contracts, SOPs, reports, offer letters | Yes (P3 upload, P4 parse) |
| Presentations | PPTX, PDF exports | Board decks, QBRs, pitches, training | Yes |
| Spreadsheets | XLSX, CSV | Budgets, ledgers, price lists, trackers, vendor lists | Yes (queryable from P7) |
| Scanned files | Scanned PDF, JPG, PNG | Signed contracts, invoices, receipts | Scanned PDFs yes (LlamaParse OCR, P4); standalone images not now (D-023) |
| Email | EML, MSG + attachments | Approvals, vendor threads, decisions | **Not now** (D-023) |
| Wiki/web exports | HTML, MD | Confluence or Notion exports, intranet pages | MD yes; HTML not now (D-023) |
| Meeting records | VTT, SRT, TXT | Meeting notes, call transcripts | TXT yes; VTT/SRT not now (D-023) |

## Simple query types

| # | Query type | Example | Tool chain | From phase |
| --- | --- | --- | --- | --- |
| 1 | Find a file by name | "Find the travel policy" | `find_files` (fuzzy) | 3 |
| 2 | List files by attribute | "All contracts with Acme" | `list_files` + tags/entities in scope | 3 (path/type/date), 6 (tags/entities) |
| 3 | Recent uploads | "What was added to finance this week?" | `list_files` sorted by upload date | 3 |
| 4 | Latest version | "Latest pricing deck?" | `find_files` → `similar_files(by=name)` | 3 / 6 |
| 5 | Fact in a known document | "Notice period in the Acme contract?" | `find_files` → `keyword_search` (scoped) → `read` | 5 |
| 6 | Policy / how-to | "Leave days for new joiners?" | `semantic_search` (hybrid, HR tag) → `read` | 5 (better with 6) |
| 7 | Exact code or ID | "Find PO-48213" / "clause 7.2" | `keyword_search` (exact/regex) | 5 |
| 8 | Which files mention a topic | "Which documents mention GDPR?" | `keyword_search(level=file)` | 5 |
| 9 | Summarise a document | "Summarise the Q3 board deck" | `get_file` outline → `read` sections; agent summarises | 4 |
| 10 | Date or deadline | "When does the Acme contract end?" | `semantic_search` (scoped) → `read` | 5 (field lookup from 8) |
| 11 | Number from a spreadsheet | "Marketing budget for Q2?" | `describe_tables` → `query_table` | 7 |
| 12 | Simple total | "Total paid to Vendor X in FY25?" | `query_table` (SUM + filter) | 7 |
| 13 | Owner or author | "Who wrote the onboarding SOP?" | `get_file` metadata | 3 |
| 14 | Compare two versions | "What changed in v3 of the leave policy?" | `similar_files(by=versions)` → `read` both | 4 |
| 15 | List items from a table | "Show the approved vendor list" | `read` table block / `query_table` | 4 / 7 |

### Worked trace — query 5

1. `find_files("acme contract", match=fuzzy)` → `Acme_MSA_2025.pdf`
2. `keyword_search("notice period", scope={doc_ids:[acme]})` → p.6 ¶3
3. `read(p.6 ¶3, expand=section)` → clause text
4. Answer: "60 days' written notice (Acme_MSA_2025.pdf, p.6 ¶3)."

Every query type resolves with the same find/list → search → read pattern.

## Gaps found (decided at the Phase 2 gate, D-023 — see `plan.md`)

- Email (EML/MSG): split into body + linked attachment files.
- HTML, VTT/SRT and standalone images: add to parsing and the Phase 3 test set.
- No numeric range filter in `scope` ("invoices over ₹1 lakh"): add amount ranges / custom fields.
- No department/owner field: add to the taxonomy.
- "Who can see this file?": today only its owner (one private workspace per user, D-043);
  sharing and per-file permissions are open (D-009).

## Out of scope for now

Multi-hop reasoning across many files, multi-year trends, joins across spreadsheets, totals over
hundreds of invoice PDFs (needs reliable amount extraction first), contradiction detection.
