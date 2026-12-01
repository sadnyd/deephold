# Parser Test Corpus — Manifest

All content is fictional (Northwind Freight Co.). Generated 2026-12-01.

| Checklist item | File(s) | What it tests | Expected / ground truth |
|---|---|---|---|
| Slide deck ≥7 slides, titles, speaker notes | `01_pptx/q3_2026_business_review.pptx` | Exit test: outline → read slide 7 → expand to its section | 10 slides. Slide 7 title = **"Fleet Electrification Programme"**, 5 bullets, notes mention "battery leasing" and "15 January". Slide 4 has a native table. Slides 6 and 10 have **no notes** (edge case). |
| 2–3 text PDFs, headings, lists, one table | `02_text_pdf/ev_charging_depot_spec.pdf`, `information_security_policy.pdf`, `route_optimisation_study.pdf` | Sections, block types, tables | Each has H1/H2 headings, bullet + numbered lists and one table (charger specs: 3 rows × 5 cols; data classes: 4 × 4; pilot results: 3 × 4). |
| 1–2 scanned PDFs | `03_scanned_pdf/scanned_invoice_NWF-0871.pdf` (1 page, flatbed-style scan, slight rotation) · `phone_photo_ops_meeting_notes.pdf` (2 pages, phone-photo style: skew, uneven light, colour cast, noise) | LlamaParse fallback / OCR | **Zero extractable text** — image-only. Invoice total should OCR as **2,19,520**; notes page 2 has an action-item table (3 rows). |
| 2 DOCX with Heading 1/2 | `04_docx/project_charter_portal_v2.docx`, `driver_onboarding_guide.docx` | Section paths | Charter goes 3 levels deep, e.g. `5. Risks > 5.1 Technical risks > 5.1.1 Mitigation`. Both contain a table and bullet/numbered lists. |
| 2 XLSX, multiple sheets | `05_xlsx/sales_2026.xlsx` (Summary, Q1–Q3 Detail, Lookups) · `warehouse_inventory.xlsx` (Stock, Suppliers, Notes, Empty Sheet) | Sheet units, table blocks | Q-detail sheets are Excel Table objects. Summary uses cross-sheet **formulas** (no cached values — formulas never calculated). `Lookups` has **two tables on one sheet**. `Notes` is free text + merged cells. `Empty Sheet` is blank. |
| A few MD/TXT/CSV | `06_plain_text/README.md`, `CHANGELOG.md`, `ops_standup_2026-11-03.txt`, `customers.csv` | Plain-text units | README has code fence + markdown table. CSV has a quoted field with an embedded comma and a **multi-line quoted field** (row C0005). |
| One non-English document | `07_non_english/chalak_suraksha_niti_hindi.docx` + `.pdf` | Language and text fidelity | Hindi (Devanagari) with headings, list, table, ₹ symbol. Note: `pypdf` extracts the PDF **garbled** (conjuncts/matras broken); `pdftotext` is near-correct. The DOCX is the text ground truth. |
| One long file (50+ pages) | `08_long_file/annual_operations_report_2026.pdf` | Size/time caps on the free worker | **56 pages**, ~14 chapters × 4 sections, 14 tables, ~190 KB of text. |
