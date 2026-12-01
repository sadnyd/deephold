# Phase 4 setup — user tasks

Phase 4 parses files into units (page, slide, sheet, section) and blocks, and adds `read`. Xberg
runs on our Render worker; LlamaParse is the hosted fallback for scans and hard layouts (D-014).

## 1. LlamaParse account and API key (needed before the fallback is built)

1. Sign up at <https://cloud.llamaindex.ai> with the same email you use for the other services.
   Pick the **free** plan. **If it asks for a card, stop** and tell the agent — D-014 assumed no
   card; we would then decide between OCR on the worker or skipping scans for now.
2. Region: choose **North America / US** if offered (our stores are US East, D-012).
3. Create an API key: *API Keys → Generate new key*, name it `deephold-dev`.
4. Paste it — never into chat — in two places, under the name `LLAMA_CLOUD_API_KEY`:
   - Render → `deephold-worker-dev` → *Environment* → *Add environment variable* → Save
     (the worker restarts). The API service does not need it (D-018).
   - GitHub → repo → *Settings → Environments → dev* → *Add environment secret*
     (the Phase 4 exit test checks the fallback on one scanned page).
5. Tell the agent "LlamaParse key added". It verifies with one tiny parse and reports credits used.

Free allowance: about 10,000 credits a month (~1,000 simple pages). The worker sends only fallback
pages there, and the agent reports the share at the Phase 4 gate.

## 2. Sample documents (needed for parser quality at the gate)

Non-confidential only — free tiers may keep inputs (AGENTS.md §9). Upload them through
`https://deephold-api-dev.onrender.com/upload` into a folder such as `/samples/`. Aim for 20+:

| Kind | Why |
| --- | --- |
| A slide deck (PPTX) with **at least 7 slides**, titles and some speaker notes | Exit test: outline, read slide 7, expand to its section |
| 2–3 text PDFs with headings, lists and one table | Sections, block types, tables |
| 1–2 scanned PDFs (photos or scans of pages) | LlamaParse fallback / OCR |
| 2 DOCX with heading styles (Heading 1/2) | Section paths |
| 2 XLSX with more than one sheet | Sheet units, table blocks |
| A few MD/TXT/CSV | Plain-text units |
| One non-English document | Language and text fidelity |
| One long file (50+ pages) | Size/time caps on the free worker |

Public reports, your own non-sensitive notes, or generated documents are all fine.
