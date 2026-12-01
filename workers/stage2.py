"""Stage 2 (`parse`): structure-preserving parse into units and blocks (D-014, D-036).

Xberg runs in text-and-structure mode with OCR and ML models off. Its document-structure nodes
(heading, paragraph, list_item, table, code; `group`/`list` containers and page breaks skipped)
are mapped to units by format:

- PDF `page:N`, PPTX `slide:N` (speaker notes become `notes` blocks), XLSX/XLS/CSV `sheet:N`
  (one `table` block per `SHEET_ROWS_PER_BLOCK` rows), DOCX/MD/TXT/JSON `section:N` (split at the
  top heading level present; `section:0` holds text before the first such heading).

`build_document` is pure (no I/O) so it is unit-tested with fake nodes; `parse_file` calls Xberg.
Blank pages are kept as units with `meta.is_blank` so the LlamaParse fallback can fill them.
"""

import asyncio
import gzip
import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

PARSER = "xberg@1.5.4"
SCHEMA = 1
SHEET_ROWS_PER_BLOCK = 50
XBERG_TIMEOUT_S = 120
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNITS = {"page": 500, "slide": 200, "sheet": 20}
MAX_SHEET_ROWS = 10_000
MAX_OCR_WHOLE_FILE_PAGES = 100  # whole-PDF fallback only for files this short (D-036)
NOTES_MARKER = "Notes:"

TEXT_SECTION_EXTS = {"txt", "md", "markdown", "json"}


class UnsupportedForParse(Exception):
    """A type stage 2 does not parse (images, HTML, legacy DOC/PPT): left at metadata_extracted."""


class ParseLimitError(Exception):
    """Over a size/page cap, or bytes the parser rejects: the version fails with this message
    (retrying cannot help)."""


# Xberg errors that mean "these bytes cannot be parsed" (not a passing fault).
_PERMANENT_XBERG_ERRORS = (
    "ParsingError",
    "ValidationError",
    "UnsupportedFormatError",
    "SecurityError",
    "PdfAnalysisError",
)


@dataclass
class Block:
    block_no: int
    seq: int
    kind: str
    text: str
    level: int | None = None
    section_seq: int | None = None
    section_label: str | None = None
    cells: dict[str, Any] | None = None

    @property
    def token_estimate(self) -> int:
        return token_estimate(self.text)


@dataclass
class Unit:
    ord: int
    unit_id: str
    kind: str
    title: str | None = None
    section_label: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    blocks: list[Block] = field(default_factory=list)
    parser: str = PARSER
    ocr: bool = False

    @property
    def char_count(self) -> int:
        return sum(len(b.text) for b in self.blocks)

    @property
    def token_estimate(self) -> int:
        return sum(b.token_estimate for b in self.blocks)


@dataclass
class ParsedDocument:
    doc_id: str
    version: int
    sha256: str
    units: list[Unit]

    def to_json_gz(self) -> bytes:
        body = {
            "schema": SCHEMA,
            "doc_id": self.doc_id,
            "version": self.version,
            "sha256": self.sha256,
            "parser": {"primary": PARSER},
            "units": [asdict(u) for u in self.units],
        }
        return gzip.compress(json.dumps(body, ensure_ascii=False).encode("utf-8"), mtime=0)


def token_estimate(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


def unit_kind_for(kind: str, name: str) -> str:
    """Unit kind from the stage-1 kind and the file extension; raises for types we skip."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if kind == "pdf":
        return "page"
    if kind == "pptx":
        return "slide"
    if kind == "xlsx" or (kind == "ole" and ext == "xls") or (kind == "text" and ext == "csv"):
        return "sheet"
    if kind == "docx" or (kind == "text" and ext in TEXT_SECTION_EXTS):
        return "section"
    raise UnsupportedForParse(f"{kind}/{ext or 'no extension'} is not parsed")


# --- Xberg node access -------------------------------------------------------------------


@dataclass(frozen=True)
class Node:
    """The parts of an Xberg document node we use (decoupled for tests)."""

    page: int | None
    content: dict[str, Any]


@dataclass(frozen=True)
class PageInfo:
    number: int
    is_blank: bool = False
    sheet_name: str | None = None
    section_name: str | None = None
    has_notes: bool = False
    parser: str | None = None  # set when another parser (LlamaParse) produced this page
    ocr_skipped: str | None = None  # why a blank page was not OCR'd: budget, page_cap, error


@dataclass
class OcrOutcome:
    """What the OCR fallback returned: nodes per 1-based page, and pages it did not do."""

    parser: str
    nodes: dict[int, list[Node]] = field(default_factory=dict)
    skipped: dict[int, str] = field(default_factory=dict)


# (file bytes, file name, 1-based pages or None for the whole file, page count) -> outcome
OcrHook = Callable[[bytes, str, list[int] | None, int], OcrOutcome]


def _cell_text(value: object) -> str:
    return " ".join(str(value or "").split())


def _grid_rows(grid: dict[str, Any]) -> list[list[str]]:
    rows, cols = int(grid.get("rows", 0)), int(grid.get("cols", 0))
    out = [["" for _ in range(cols)] for _ in range(rows)]
    for cell in grid.get("cells", []):
        r, c = int(cell.get("row", 0)), int(cell.get("col", 0))
        if 0 <= r < rows and 0 <= c < cols:
            out[r][c] = _cell_text(cell.get("content"))
    return out


def table_markdown(header: list[str], rows: list[list[str]]) -> str:
    def line(cells: list[str]) -> str:
        return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"

    out = [line(header), "| " + " | ".join("---" for _ in header) + " |"]
    out.extend(line(r) for r in rows)
    return "\n".join(out)


# --- Mapping -----------------------------------------------------------------------------


class _Builder:
    def __init__(self, unit_kind: str) -> None:
        self.unit_kind = unit_kind
        self.units: list[Unit] = []
        self.seq = 0
        self.headings: list[tuple[int, str, int]] = []  # (level, text, seq)

    def unit(self, unit_id: str, **kw: Any) -> Unit:
        u = Unit(ord=len(self.units) + 1, unit_id=unit_id, kind=self.unit_kind, **kw)
        self.units.append(u)
        return u

    def label(self) -> str | None:
        return " > ".join(t for _, t, _ in self.headings) or None

    def add(self, unit: Unit, kind: str, text: str, **kw: Any) -> Block | None:
        if not text.strip() and kind != "table":
            return None
        self.seq += 1
        if kind == "heading":
            level = int(kw.get("level") or 1)
            while self.headings and self.headings[-1][0] >= level:
                self.headings.pop()
            self.headings.append((level, text.strip(), self.seq))
        block = Block(
            block_no=len(unit.blocks) + 1,
            seq=self.seq,
            kind=kind,
            text=text,
            section_seq=self.headings[-1][2] if self.headings else None,
            section_label=self.label(),
            **kw,
        )
        if not unit.blocks and unit.section_label is None:
            unit.section_label = block.section_label
        if unit.title is None and kind == "heading":
            unit.title = text.strip()
        unit.blocks.append(block)
        return block


def _content_blocks(builder: _Builder, unit: Unit, c: dict[str, Any]) -> None:
    t = c.get("node_type")
    if t == "heading":
        builder.add(unit, "heading", str(c.get("text", "")), level=int(c.get("level") or 1))
    elif t == "paragraph":
        builder.add(unit, "paragraph", str(c.get("text", "")))
    elif t == "list_item":
        builder.add(unit, "list_item", str(c.get("text", "")))
    elif t == "code":
        builder.add(unit, "code", str(c.get("text", "")))
    elif t == "caption":
        builder.add(unit, "caption", str(c.get("text", "")))
    elif t == "table":
        rows = _grid_rows(c.get("grid") or {})
        if rows:
            header, body = rows[0], rows[1:]
            builder.add(
                unit,
                "table",
                table_markdown(header, body),
                cells={"header": header, "rows": body, "row_range": [2, len(rows)]},
            )


def _paged(unit_kind: str, prefix: str, nodes: list[Node], pages: list[PageInfo]) -> list[Unit]:
    b = _Builder(unit_kind)
    by_number: dict[int, Unit] = {}
    notes_on: dict[int, bool] = {}
    for p in sorted(pages, key=lambda p: p.number):
        meta: dict[str, Any] = {}
        if p.is_blank:
            meta["is_blank"] = True
        if p.section_name:
            meta["ppt_section"] = p.section_name
        if p.ocr_skipped:
            meta["ocr_skipped"] = p.ocr_skipped
        extra: dict[str, Any] = {"parser": p.parser, "ocr": True} if p.parser else {}
        by_number[p.number] = b.unit(f"{prefix}:{p.number}", meta=meta, **extra)
        notes_on[p.number] = False
    has_notes = {p.number for p in pages if p.has_notes}
    current = min(by_number) if by_number else 1
    for n in nodes:
        if n.page is not None:
            current = n.page
        unit = by_number.get(current)
        if unit is None:  # a node on a page Xberg did not list: add the page
            unit = by_number[current] = b.unit(f"{prefix}:{current}")
        c = n.content
        if (
            unit_kind == "slide"
            and current in has_notes
            and c.get("node_type") == "paragraph"
            and str(c.get("text", "")).strip() == NOTES_MARKER
        ):
            notes_on[current] = True
            continue
        if notes_on.get(current) and c.get("node_type") in {"paragraph", "list_item"}:
            b.add(unit, "notes", str(c.get("text", "")))
            continue
        _content_blocks(b, unit, c)
    b.units.sort(key=lambda u: int(u.unit_id.split(":")[1]))
    for i, u in enumerate(b.units, 1):
        u.ord = i
    return b.units


def _sheets(nodes: list[Node], pages: list[PageInfo]) -> list[Unit]:
    b = _Builder("sheet")
    names = {p.number: p.sheet_name for p in pages}
    blank = {p.number for p in pages if p.is_blank}
    units: dict[int, Unit] = {}
    for number in sorted(names) or [1]:
        meta: dict[str, Any] = {"sheet_name": names.get(number)}
        if number in blank:
            meta["is_blank"] = True
        units[number] = b.unit(f"sheet:{number}", title=names.get(number), meta=meta)
    current = min(units)
    for n in nodes:
        if n.page is not None:
            current = n.page
        unit = units.get(current) or units[min(units)]
        c = n.content
        if c.get("node_type") != "table":
            continue  # the sheet-name heading is synthetic; the name is the unit title
        rows = _grid_rows(c.get("grid") or {})
        if not rows:
            continue
        if len(rows) - 1 > MAX_SHEET_ROWS:
            raise ParseLimitError(
                f"sheet {unit.title or unit.unit_id} has {len(rows) - 1} rows; the limit is "
                f"{MAX_SHEET_ROWS}"
            )
        header, body = rows[0], rows[1:]
        for start in range(0, max(len(body), 1), SHEET_ROWS_PER_BLOCK):
            part = body[start : start + SHEET_ROWS_PER_BLOCK]
            first = start + 2  # sheet row numbers: the header is row 1
            b.add(
                unit,
                "table",
                table_markdown(header, part),
                cells={"header": header, "rows": part, "row_range": [first, first + len(part) - 1]},
            )
    return b.units


def _sections(nodes: list[Node]) -> list[Unit]:
    b = _Builder("section")
    levels = [
        int(n.content.get("level") or 1) for n in nodes if n.content.get("node_type") == "heading"
    ]
    top = min(levels) if levels else None
    unit: Unit | None = None
    number = 0
    for n in nodes:
        c = n.content
        if c.get("node_type") == "heading" and int(c.get("level") or 1) == top:
            number += 1
            unit = b.unit(f"section:{number}")
        elif unit is None:
            unit = b.unit("section:0")
        _content_blocks(b, unit, c)
    if not b.units:
        b.unit("section:0")
    return [u for u in b.units if u.blocks or len(b.units) == 1]


def build_document(
    doc_id: str,
    version: int,
    sha256: str,
    unit_kind: str,
    nodes: list[Node],
    pages: list[PageInfo],
) -> ParsedDocument:
    if unit_kind == "page":
        units = _paged("page", "page", nodes, pages)
    elif unit_kind == "slide":
        units = _paged("slide", "slide", nodes, pages)
    elif unit_kind == "sheet":
        units = _sheets(nodes, pages)
    else:
        units = _sections(nodes)
    cap = MAX_UNITS.get(unit_kind)
    if cap is not None and len(units) > cap:
        raise ParseLimitError(f"{len(units)} {unit_kind}s; the limit is {cap}")
    for i, u in enumerate(units, 1):
        u.ord = i
    return ParsedDocument(doc_id, version, sha256, units)


# --- PowerPoint sections (Xberg does not report them) -----------------------------------

_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_P14 = "{http://schemas.microsoft.com/office/powerpoint/2010/main}"


def pptx_sections(path: Path) -> dict[int, str]:
    """Slide number -> PowerPoint section name, from `ppt/presentation.xml`. Empty when the deck
    has no sections or the part cannot be read (sections are optional)."""
    import zipfile

    from defusedxml import ElementTree

    try:
        with zipfile.ZipFile(path) as zf:
            info = zf.getinfo("ppt/presentation.xml")
            if info.file_size > 4 * 1024 * 1024:
                return {}
            root = ElementTree.fromstring(zf.read(info))
    except Exception:
        return {}
    order = {
        el.get("id"): i
        for i, el in enumerate(root.iter(f"{_P}sldId"), 1)
        if el.get("id") is not None
    }
    out: dict[int, str] = {}
    for section in root.iter(f"{_P14}section"):
        name = (section.get("name") or "").strip()
        for sld in section.iter(f"{_P14}sldId"):
            number = order.get(sld.get("id"))
            if number is not None and name:
                out[number] = name[:200]
    return out


# --- Xberg -------------------------------------------------------------------------------


def _xberg_nodes(result: Any) -> tuple[list[Node], list[PageInfo]]:
    nodes: list[Node] = []
    document = getattr(result, "document", None)
    for n in getattr(document, "nodes", None) or []:
        content = json.loads(str(n.content))
        if content.get("node_type") in {"group", "list", "page_break"}:
            continue
        nodes.append(Node(page=n.page, content=content))
    pages = [
        PageInfo(
            number=int(p.page_number),
            is_blank=bool(p.is_blank),
            sheet_name=p.sheet_name,
            section_name=p.section_name,
            has_notes=bool((p.speaker_notes or "").strip()),
        )
        for p in getattr(result, "pages", None) or []
    ]
    return nodes, pages


def merge_ocr(
    nodes: list[Node], pages: list[PageInfo], outcome: OcrOutcome
) -> tuple[list[Node], list[PageInfo]]:
    """Replace OCR'd pages' nodes with the fallback's and mark those pages; keep page order."""
    resolved: list[Node] = []
    current = min((p.number for p in pages), default=1)
    for n in nodes:  # give every node its page (Xberg leaves some None: inherit the last)
        if n.page is not None:
            current = n.page
        resolved.append(n if n.page is not None else Node(current, n.content))
    done = set(outcome.nodes)
    merged = [n for n in resolved if n.page not in done]
    for number, extra in outcome.nodes.items():
        merged.extend(Node(number, x.content) for x in extra)
    merged.sort(key=lambda n: n.page or 0)  # stable: reading order within a page is kept
    numbers = {p.number for p in pages} | done
    by_number = {p.number: p for p in pages}
    infos: list[PageInfo] = []
    for number in sorted(numbers):
        p = by_number.get(number, PageInfo(number))
        if number in done:
            p = PageInfo(
                number,
                is_blank=not outcome.nodes[number],
                section_name=p.section_name,
                parser=outcome.parser,
            )
        elif number in outcome.skipped:
            p = PageInfo(
                number,
                p.is_blank,
                p.sheet_name,
                p.section_name,
                p.has_notes,
                ocr_skipped=outcome.skipped[number],
            )
        infos.append(p)
    return merged, infos


def parse_file(
    path: Path,
    name: str,
    kind: str,
    doc_id: str,
    version: int,
    sha256: str,
    ocr: OcrHook | None = None,
    page_count: int | None = None,
) -> ParsedDocument:
    """Xberg first. For PDFs, `ocr` (LlamaParse) fills pages Xberg finds blank, and parses the
    whole file when Xberg cannot read it."""
    unit_kind = unit_kind_for(kind, name)
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise ParseLimitError(f"file is {size} bytes; the parse limit is {MAX_FILE_BYTES}")
    import xberg
    from xberg import ExtractInput, ExtractionConfig, PageConfig

    config = ExtractionConfig(
        disable_ocr=True,
        include_document_structure=True,
        pages=PageConfig(extract_pages=True),
        extraction_timeout_secs=XBERG_TIMEOUT_S,
        use_cache=False,
    )
    data = path.read_bytes()

    async def run() -> Any:
        return await asyncio.wait_for(
            xberg.extract(ExtractInput(kind="bytes", bytes=data, filename=name), config),
            XBERG_TIMEOUT_S + 10,
        )

    try:
        result = asyncio.run(run()).results[0]
    except Exception as exc:
        if unit_kind == "page" and ocr is not None:
            count = page_count or 0
            permanent = type(exc).__name__ in _PERMANENT_XBERG_ERRORS
            if not 1 <= count <= MAX_OCR_WHOLE_FILE_PAGES:
                if not permanent:
                    raise  # a passing fault: the job retries
                raise ParseLimitError(
                    f"the parser could not read this file ({type(exc).__name__}) and it is too "
                    f"long for the fallback ({count} pages; limit {MAX_OCR_WHOLE_FILE_PAGES})"
                ) from exc
            outcome = ocr(data, name, None, count)
            if not outcome.nodes:
                reason = next(iter(outcome.skipped.values()), "no pages returned")
                raise ParseLimitError(
                    f"the parser could not read this file ({type(exc).__name__}); "
                    f"fallback: {reason}"
                ) from exc
            empty = [PageInfo(n, is_blank=True) for n in range(1, count + 1)]
            nodes, pages = merge_ocr([], empty, outcome)
            return build_document(doc_id, version, sha256, unit_kind, nodes, pages)
        if type(exc).__name__ in _PERMANENT_XBERG_ERRORS:
            err = type(exc).__name__
            raise ParseLimitError(f"the parser could not read this file ({err})") from exc
        raise
    nodes, pages = _xberg_nodes(result)
    blank = [p.number for p in pages if p.is_blank]
    if unit_kind == "page" and blank and ocr is not None:
        nodes, pages = merge_ocr(nodes, pages, ocr(data, name, blank, len(pages)))
    if unit_kind == "slide":
        sections = pptx_sections(path)
        pages = [
            PageInfo(p.number, p.is_blank, p.sheet_name, sections.get(p.number), p.has_notes)
            if sections.get(p.number)
            else p
            for p in pages
        ]
    return build_document(doc_id, version, sha256, unit_kind, nodes, pages)
