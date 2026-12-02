"""Phase 4: locator, stage-2 mapping (no Xberg, no network), the parse stage and `read` assembly."""

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from shared.locator import Locator, LocatorError
from shared.parsed import ParsedReader, ReadError, Target, assemble
from workers.jobs import PermanentError, VersionToProcess, parsed_key, run_parse_stage
from workers.stage2 import (
    SHEET_ROWS_PER_BLOCK,
    Node,
    PageInfo,
    ParseLimitError,
    UnsupportedForParse,
    build_document,
    table_markdown,
    unit_kind_for,
)

DOC = "d_3576d78c171b5639"

# --- locator ---------------------------------------------------------------------------------


def test_locator_round_trip() -> None:
    for text in (
        f"{DOC}@1",
        f"{DOC}@1/slide:7",
        f"{DOC}@3/page:12/b:4",
        f"{DOC}@3/page:12/b:4#0-120",
        f"{DOC}@3/page:12/b:4-6",
        f"{DOC}@1/section:0/b:1",
        f"{DOC}@2/sheet:2",
    ):
        assert Locator.parse(text).to_string() == text


def test_locator_object_and_labels_ignored() -> None:
    loc = Locator.parse({"doc_id": DOC, "version": 1, "unit": "slide:7", "path": "/x.pptx"})
    assert loc.to_string() == f"{DOC}@1/slide:7"
    assert Locator.parse(f"{DOC}@1/slide:7/b:3").block_no == 3


def test_locator_block_range() -> None:
    loc = Locator.parse(f"{DOC}@1/page:2/b:4-6")
    assert (loc.block_no, loc.block_last) == (4, 6)
    one = Locator.parse(f"{DOC}@1/page:2/b:4")
    assert (one.block_no, one.block_last) == (4, 4)
    obj = Locator.parse({"doc_id": DOC, "version": 1, "unit": "page:2", "block": "b:4-6"})
    assert obj.to_string() == f"{DOC}@1/page:2/b:4-6"


class _BlockCursor:
    """Fake cursor for `_range`: unit page:2 is ord 2 with blocks 1-5 at seq 21-25."""

    def __init__(self) -> None:
        self.row: dict[str, Any] | None = None

    def execute(self, sql: str, params: dict[str, Any]) -> None:
        if "FROM units u" in sql:
            self.row = {"ord": 2, "kind": "page", "meta": None, "lo": 21, "hi": 25}
        else:
            no = params["no"]
            self.row = (
                {"seq": 20 + no, "kind": "paragraph", "level": None, "section_seq": None}
                if 1 <= no <= 5
                else None
            )

    def fetchone(self) -> dict[str, Any] | None:
        return self.row


def test_read_range_covers_every_block_in_a_run() -> None:
    reader = ParsedReader("postgresql://unused", "default")
    key = {"doc": DOC, "ver": 1}
    run = Locator.parse(f"{DOC}@1/page:2/b:2-4")
    assert reader._range(_BlockCursor(), key, run, "block") == (22, 24, "block", 2)
    one = Locator.parse(f"{DOC}@1/page:2/b:3")
    assert reader._range(_BlockCursor(), key, one, "block") == (23, 23, "block", 2)
    assert reader._range(_BlockCursor(), key, one, "unit") == (21, 25, "unit", 2)
    with pytest.raises(ReadError):
        reader._range(_BlockCursor(), key, Locator.parse(f"{DOC}@1/page:2/b:4-9"), "block")


@pytest.mark.parametrize(
    "bad",
    [
        "d_123@1",
        f"{DOC}@0",
        f"{DOC}@1/slide:0",
        f"{DOC}@1/chapter:2",
        f"{DOC}@1/b:2",
        f"{DOC}@1/page:1/b:0",
        f"{DOC}@1/page:1/b:2#5-5",
        f"{DOC}@1/page:1/b:2#9-3",
        f"{DOC}@1/page:1#0-3",
        f"{DOC}@1/page:1/b:2; DROP TABLE",
        f"{DOC}@1/section:07",
        f"{DOC}@1/page:1/b:4-4",
        f"{DOC}@1/page:1/b:6-4",
        f"{DOC}@1/page:1/b:4-6#0-3",
        f"{DOC}@1/page:1/b:0-3",
    ],
)
def test_locator_rejects(bad: str) -> None:
    with pytest.raises(LocatorError):
        Locator.parse(bad)


def test_locator_object_rejects_block_without_unit() -> None:
    with pytest.raises(LocatorError):
        Locator.parse({"doc_id": DOC, "version": 1, "block": "b:2"})


# --- mapping ---------------------------------------------------------------------------------


def _n(page: int | None, node_type: str, **kw: Any) -> Node:
    return Node(page=page, content={"node_type": node_type, **kw})


def _grid(rows: list[list[str]]) -> dict[str, Any]:
    cells = [
        {"content": v, "row": r, "col": c, "row_span": 1, "col_span": 1}
        for r, row in enumerate(rows)
        for c, v in enumerate(row)
    ]
    return {"rows": len(rows), "cols": len(rows[0]), "cells": cells}


def test_unit_kind_for() -> None:
    assert unit_kind_for("pdf", "a.pdf") == "page"
    assert unit_kind_for("pptx", "a.pptx") == "slide"
    assert unit_kind_for("xlsx", "a.xlsx") == "sheet"
    assert unit_kind_for("ole", "legacy.XLS") == "sheet"
    assert unit_kind_for("text", "c.csv") == "sheet"
    assert unit_kind_for("docx", "a.docx") == "section"
    assert unit_kind_for("text", "r.md") == "section"
    for kind, name in (("image", "a.png"), ("text", "p.html"), ("ole", "old.doc")):
        with pytest.raises(UnsupportedForParse):
            unit_kind_for(kind, name)


def test_slides_titles_notes_and_order() -> None:
    nodes = [
        _n(1, "heading", level=2, text="Q3 Review"),
        _n(1, "paragraph", text="Leadership team"),
        _n(1, "paragraph", text="Notes:"),
        _n(1, "paragraph", text="Welcome everyone."),
        _n(2, "heading", level=2, text="Agenda"),
        _n(2, "paragraph", text="Notes:"),  # slide 2 has no speaker notes: a real paragraph
        _n(2, "table", grid=_grid([["Region", "Rev"], ["South", "10"]])),
    ]
    pages = [PageInfo(1, has_notes=True, section_name="Intro"), PageInfo(2)]
    doc = build_document(DOC, 1, "h", "slide", nodes, pages)
    s1, s2 = doc.units
    assert (s1.unit_id, s1.title, s1.meta) == ("slide:1", "Q3 Review", {"ppt_section": "Intro"})
    assert [(b.block_no, b.kind, b.text) for b in s1.blocks] == [
        (1, "heading", "Q3 Review"),
        (2, "paragraph", "Leadership team"),
        (3, "notes", "Welcome everyone."),
    ]
    assert [b.kind for b in s2.blocks] == ["heading", "paragraph", "table"]
    assert s2.blocks[2].text == "| Region | Rev |\n| --- | --- |\n| South | 10 |"
    assert [b.seq for u in doc.units for b in u.blocks] == [1, 2, 3, 4, 5, 6]
    assert s2.blocks[1].section_label == "Agenda" and s2.blocks[1].section_seq == 4


def test_pages_keep_blank_pages_and_inherit_page_numbers() -> None:
    nodes = [
        _n(1, "heading", level=1, text="Report"),
        _n(None, "paragraph", text="still page 1"),
        _n(3, "heading", level=2, text="Costs"),
        _n(3, "list_item", text="Cloud"),
    ]
    pages = [PageInfo(1), PageInfo(2, is_blank=True), PageInfo(3)]
    doc = build_document(DOC, 1, "h", "page", nodes, pages)
    assert [u.unit_id for u in doc.units] == ["page:1", "page:2", "page:3"]
    assert [b.text for b in doc.units[0].blocks] == ["Report", "still page 1"]
    assert doc.units[1].blocks == [] and doc.units[1].meta == {"is_blank": True}
    cloud = doc.units[2].blocks[1]
    assert cloud.section_label == "Report > Costs" and cloud.kind == "list_item"


def test_sheets_split_rows_and_keep_header() -> None:
    rows = [["id", "name"]] + [[str(i), f"n{i}"] for i in range(1, SHEET_ROWS_PER_BLOCK + 6)]
    nodes = [_n(1, "heading", level=2, text="Stock"), _n(1, "table", grid=_grid(rows))]
    doc = build_document(DOC, 1, "h", "sheet", nodes, [PageInfo(1, sheet_name="Stock")])
    (sheet,) = doc.units
    assert sheet.title == "Stock" and [b.kind for b in sheet.blocks] == ["table", "table"]
    first, second = sheet.blocks
    assert first.cells is not None and second.cells is not None
    assert first.cells["row_range"] == [2, SHEET_ROWS_PER_BLOCK + 1]
    assert second.cells["row_range"] == [SHEET_ROWS_PER_BLOCK + 2, SHEET_ROWS_PER_BLOCK + 6]
    assert second.text.startswith("| id | name |")


def test_csv_without_pages_is_one_sheet() -> None:
    doc = build_document(DOC, 1, "h", "sheet", [_n(None, "table", grid=_grid([["a"], ["1"]]))], [])
    assert [u.unit_id for u in doc.units] == ["sheet:1"] and len(doc.units[0].blocks) == 1


def test_sections_split_at_top_heading_level_with_preamble() -> None:
    nodes = [
        _n(None, "paragraph", text="Intro text"),
        _n(None, "heading", level=2, text="Scope"),
        _n(None, "heading", level=3, text="In"),
        _n(None, "paragraph", text="a"),
        _n(None, "heading", level=2, text="Risks"),
        _n(None, "code", text="SELECT 1;"),
    ]
    doc = build_document(DOC, 1, "h", "section", nodes, [])
    assert [(u.unit_id, u.title) for u in doc.units] == [
        ("section:0", None),
        ("section:1", "Scope"),
        ("section:2", "Risks"),
    ]
    assert doc.units[1].blocks[2].section_label == "Scope > In"


def test_plain_text_without_headings_is_section_zero() -> None:
    doc = build_document(DOC, 1, "h", "section", [_n(None, "paragraph", text="x")], [])
    assert [u.unit_id for u in doc.units] == ["section:0"]


def test_unit_cap() -> None:
    pages = [PageInfo(i) for i in range(1, 202)]
    with pytest.raises(ParseLimitError):
        build_document(DOC, 1, "h", "slide", [], pages)


def test_table_markdown_escapes_pipes() -> None:
    assert table_markdown(["a|b"], [["x"]]) == "| a\\|b |\n| --- |\n| x |"


# --- parse stage -----------------------------------------------------------------------------


def _version(data: bytes, kind: str | None = "text", name: str = "notes.txt") -> VersionToProcess:
    return VersionToProcess(
        doc_id=DOC,
        version=2,
        name=name,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        blob_key=f"dev/raw/default/{DOC}/v2/{name}",
        status="metadata_extracted",
        kind=kind,
    )


def _download(data: bytes) -> Any:
    def download(_key: str, dest: Path) -> None:
        dest.write_bytes(data)

    return download


def test_parsed_key() -> None:
    assert parsed_key(f"dev/raw/default/{DOC}/v2/a_b.pdf") == (
        f"dev/parsed/default/{DOC}/v2/parsed.json.gz"
    )


def test_run_parse_stage_writes_json_to_b2() -> None:
    pytest.importorskip("xberg")
    data = b"# Title\n\nHello world.\n\n## Part\n\nMore text.\n"
    stored: dict[str, bytes] = {}
    parsed = run_parse_stage(
        _version(data, name="r.md"),
        _download(data),
        lambda key, body, _ct: stored.__setitem__(key, body),
    )
    assert parsed is not None
    (key,) = stored
    assert key == f"dev/parsed/default/{DOC}/v2/parsed.json.gz"
    body = json.loads(gzip.decompress(stored[key]))
    assert body["schema"] == 1 and body["doc_id"] == DOC and body["version"] == 2
    texts = [b["text"] for u in body["units"] for b in u["blocks"]]
    assert "Hello world." in texts and "More text." in texts


def test_run_parse_stage_rechecks_hash_and_skips_unsupported() -> None:
    data = b"hello"
    with pytest.raises(PermanentError):
        run_parse_stage(_version(data), _download(b"jello"), lambda *_: None)
    stored: list[str] = []
    png = _version(data, kind="image", name="a.png")
    assert run_parse_stage(png, _download(data), lambda k, *_: stored.append(k)) is None
    assert stored == []
    with pytest.raises(PermanentError):
        run_parse_stage(_version(data, kind=None), _download(data), lambda *_: None)
    locked = VersionToProcess(**{**_version(data).__dict__, "encrypted": True})
    assert run_parse_stage(locked, _download(data), lambda k, *_: stored.append(k)) is None


def test_run_parse_stage_rejects_broken_file_permanently() -> None:
    pytest.importorskip("xberg")
    data = b"PK\x03\x04 not really a workbook"
    with pytest.raises(PermanentError, match="could not read"):
        xlsx = _version(data, kind="xlsx", name="b.xlsx")
        run_parse_stage(xlsx, _download(data), lambda *_: None)


# --- read assembly ---------------------------------------------------------------------------

TARGET = Target(DOC, 3, "/deck.pptx", "parsed", "d_00000000000000aa", 1)


def _row(unit: str, no: int, text: str, kind: str = "paragraph") -> dict[str, Any]:
    return {
        "unit_id": unit,
        "block_no": no,
        "seq": no + 100,
        "kind": kind,
        "level": None,
        "section_label": "S",
        "text": text,
        "cells": None,
        "token_estimate": max(1, len(text) // 4),
    }


def test_assemble_uses_asked_version_and_budget() -> None:
    rows = [_row("slide:7", i, "x" * 400) for i in range(1, 6)]
    out = assemble(rows, TARGET, "unit", 250, None)
    assert [b.locator for b in out.blocks] == [f"{DOC}@3/slide:7/b:1", f"{DOC}@3/slide:7/b:2"]
    assert out.truncated and out.next == f"{DOC}@3/slide:7/b:3"
    assert out.next_cursor == "103"
    assert out.tokens == 200


def test_assemble_row_cap_overflow_sets_next() -> None:
    out = assemble([_row("page:1", 1, "a")], TARGET, "doc", 1000, None, [_row("page:2", 1, "b")])
    assert out.truncated and out.next == f"{DOC}@3/page:2/b:1" and out.next_cursor == "101"
    done = assemble([_row("page:1", 1, "a")], TARGET, "doc", 1000, None, [])
    assert not done.truncated and done.next_cursor is None


def test_assemble_always_returns_one_block() -> None:
    out = assemble([_row("page:1", 1, "y" * 4000)], TARGET, "block", 100, None)
    assert len(out.blocks) == 1 and not out.truncated


def test_assemble_char_range() -> None:
    out = assemble([_row("slide:7", 2, "Hello, world")], TARGET, "block", 100, (7, 50))
    assert out.blocks[0].text == "world"
    assert out.blocks[0].locator == f"{DOC}@3/slide:7/b:2#7-12"


def test_assemble_empty_unit_has_note() -> None:
    out = assemble([], TARGET, "unit", 100, None)
    assert out.blocks == [] and out.note


def test_pptx_sections(tmp_path: Path) -> None:
    import zipfile

    from workers.stage2 import pptx_sections

    xml = (
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
        ' xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">'
        '<p:sldIdLst><p:sldId id="256"/><p:sldId id="257"/><p:sldId id="258"/></p:sldIdLst>'
        '<p:extLst><p:ext uri="x"><p14:sectionLst>'
        '<p14:section name="Intro"><p14:sldIdLst><p14:sldId id="256"/></p14:sldIdLst></p14:section>'
        '<p14:section name="Results"><p14:sldIdLst><p14:sldId id="257"/><p14:sldId id="258"/>'
        "</p14:sldIdLst></p14:section></p14:sectionLst></p:ext></p:extLst></p:presentation>"
    )
    deck = tmp_path / "d.pptx"
    with zipfile.ZipFile(deck, "w") as zf:
        zf.writestr("ppt/presentation.xml", xml)
    assert pptx_sections(deck) == {1: "Intro", 2: "Results", 3: "Results"}
    (tmp_path / "bad.pptx").write_bytes(b"not a zip")
    assert pptx_sections(tmp_path / "bad.pptx") == {}
