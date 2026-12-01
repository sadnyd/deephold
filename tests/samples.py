"""Generated sample files for stage 1 unit tests and the Phase 3 exit test.

Nothing confidential and no network: every file is built in memory. `mixed_set(marker)` returns
20 files of mixed types; the marker is written into each file so every exit-test run uploads new
bytes (identical bytes would be deduplicated instead of uploaded, D-027).
"""

import io
import zipfile
from dataclasses import dataclass, field
from typing import Any

from pypdf import PdfWriter

EN = (
    "The quarterly finance review covers cloud spending, payroll and office costs. "
    "Cloud costs grew eighteen percent, mainly because of the new data platform."
)
DE = (
    "Der Quartalsbericht beschreibt die Ausgaben für Cloud-Dienste, Gehälter und Büros. "
    "Die Kosten sind gestiegen, vor allem wegen der neuen Datenplattform im Unternehmen."
)
FR = (
    "Le rapport trimestriel décrit les dépenses de cloud, les salaires et les bureaux. "
    "Les coûts du cloud ont augmenté à cause de la nouvelle plateforme de données."
)
CORE = (
    '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
    'core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:dcterms="http://purl.org/dc/terms/"><dc:title>Board Deck</dc:title>'
    "<dc:creator>Asha</dc:creator><dcterms:created>2025-04-01T10:00:00Z</dcterms:created>"
    "</cp:coreProperties>"
)
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")


def text_pdf(text: str, marker: str = "") -> bytes:
    """A one-page PDF with real text, written by hand (pypdf cannot add text)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    info = b"<< /Title (FY25 Finance Review) /Author (Finance Team)"
    info += f" /Subject ({marker})".encode() if marker else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        info + b" >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def blank_pdf(pages: int, password: str | None = None, marker: str = "") -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(612, 792)
    meta = {"/Title": "Scanned contract"}
    if marker:
        meta["/Subject"] = marker
    writer.add_metadata(meta)
    if password:
        writer.encrypt(user_password=password, owner_password=password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def zip_parts(parts: dict[str, str], marker: str = "") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, body in parts.items():
            zf.writestr(name, body)
        if marker:
            zf.writestr("customXml/run.txt", marker)
    return out.getvalue()


def docx(text: str, marker: str = "") -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    return zip_parts(
        {
            "docProps/core.xml": CORE,
            "docProps/app.xml": (
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
                'extended-properties"><Pages>3</Pages></Properties>'
            ),
            "word/document.xml": f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>{text}'
            "</w:t></w:r></w:p></w:body></w:document>",
        },
        marker,
    )


def pptx(slides: int, marker: str = "") -> bytes:
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    parts = {"docProps/core.xml": CORE, "ppt/presentation.xml": "<p/>"}
    for i in range(1, slides + 1):
        parts[f"ppt/slides/slide{i}.xml"] = f'<s xmlns:a="{a}"><a:t>{EN}</a:t></s>'
    return zip_parts(parts, marker)


def xlsx(marker: str = "") -> bytes:
    s = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    return zip_parts(
        {
            "xl/workbook.xml": f'<workbook xmlns="{s}"><sheets><sheet name="Opex"/>'
            '<sheet name="Capex"/></sheets></workbook>',
            "xl/sharedStrings.xml": f'<sst xmlns="{s}"><si><t>Cloud</t></si></sst>',
        },
        marker,
    )


@dataclass(frozen=True)
class Sample:
    name: str
    data: bytes
    mime: str  # expected detected MIME type
    meta: dict[str, Any] = field(default_factory=dict)  # expected file_meta subset


def mixed_set(marker: str) -> list[Sample]:
    """20 files of mixed types, each carrying `marker`, with the stage 1 result expected."""
    tail = f"\nrun {marker}\n".encode()
    pdf = "application/pdf"
    ooxml = "application/vnd.openxmlformats-officedocument."
    return [
        Sample(
            "report.pdf",
            text_pdf(EN, marker),
            pdf,
            {"kind": "pdf", "page_count": 1, "needs_ocr": False, "language": "en"},
        ),
        Sample(
            "scan.pdf",
            blank_pdf(3, marker=marker),
            pdf,
            {"kind": "pdf", "page_count": 3, "needs_ocr": True},
        ),
        Sample("locked.pdf", blank_pdf(2, "pw", marker), pdf, {"encrypted": True}),
        Sample(
            "memo.docx",
            docx(DE, marker),
            ooxml + "wordprocessingml.document",
            {"kind": "docx", "page_count": 3, "language": "de", "title": "Board Deck"},
        ),
        Sample(
            "deck.pptx",
            pptx(12, marker),
            ooxml + "presentationml.presentation",
            {"kind": "pptx", "slide_count": 12},
        ),
        Sample(
            "budget.xlsx",
            xlsx(marker),
            ooxml + "spreadsheetml.sheet",
            {"kind": "xlsx", "sheet_count": 2, "sheet_names": ["Opex", "Capex"]},
        ),
        Sample(
            "secret.docx",
            OLE_MAGIC + b"\x00" * 500 + ENCRYPTED_PACKAGE + tail,
            "application/x-ole-storage",
            {"kind": "ole", "encrypted": True},
        ),
        Sample(
            "legacy.xls",
            OLE_MAGIC + b"\x00" * 500 + tail,
            "application/vnd.ms-excel",
            {"kind": "ole", "encrypted": False},
        ),
        Sample(
            "regions.csv",
            b"region,amount\nIN,10\nUS,20" + tail,
            "text/csv",
            {"kind": "text", "line_count": 4},
        ),
        Sample(
            "readme.md",
            ("# Overview\n\n" + EN).encode() + tail,
            "text/markdown",
            {"kind": "text", "language": "en"},
        ),
        Sample("notes.txt", EN.encode() + tail, "text/plain", {"language": "en"}),
        Sample("notes-fr.txt", FR.encode() + tail, "text/plain", {"language": "fr"}),
        Sample(
            "data.json",
            b'{"region": "IN", "amount": 10}' + tail,
            "application/json",
            {"kind": "text"},
        ),
        Sample(
            "page.html",
            b"<html><body><p>Hello</p></body></html>" + tail,
            "text/html",
            {"kind": "text"},
        ),
        Sample(
            "diagram.png",
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 32 + tail,
            "image/png",
            {"kind": "image", "needs_ocr": True},
        ),
        Sample(
            "photo.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 32 + tail, "image/jpeg", {"kind": "image"}
        ),
        Sample(
            "archive.zip", zip_parts({"a.txt": "a"}, marker), "application/zip", {"kind": "zip"}
        ),
        Sample(
            "blob.bin",
            b"\x00\x01\x02\x03binary" + tail,
            "application/octet-stream",
            {"kind": "unknown"},
        ),
        Sample(
            "FY25_Finance_Review.pptx",
            pptx(7, marker),
            ooxml + "presentationml.presentation",
            {"slide_count": 7},
        ),
        Sample("Q3 Vendor Invoice.pdf", text_pdf(EN, marker + "-inv"), pdf, {"page_count": 1}),
    ]


# --- Phase 4 ----------------------------------------------------------------------------------

DECK_SECTIONS = {
    "Opening": [1, 2],
    "Results": [3, 4, 5, 6],
    "Electrification": [7, 8, 9],
    "Appendix": [10],
}


def deck_slides(marker: str) -> list[dict[str, Any]]:
    """Title, bullets and notes of the Phase 4 deck; slide 7 is the one the exit test reads."""
    slides = []
    for n in range(1, 11):
        slides.append(
            {
                "title": f"Slide {n} title {marker}",
                "bullets": [f"Point {n}.{i} for run {marker}" for i in (1, 2)],
                "notes": f"Speaker notes for slide {n}, run {marker}.",
            }
        )
    slides[6] = {
        "title": f"Fleet Electrification {marker}",
        "bullets": [
            "Phase 1: 120 electric light trucks in Bengaluru and Pune",
            "Open question: battery leasing vs ownership",
        ],
        "notes": f"Slide 7 decision ({marker}): choose leasing or ownership before 15 January.",
    }
    return slides


def deck_with_sections(marker: str) -> bytes:
    """A real 10-slide PPTX (python-pptx) with speaker notes and PowerPoint sections."""
    import io

    from lxml import etree
    from pptx import Presentation

    prs = Presentation()
    for spec in deck_slides(marker):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = spec["title"]
        body = slide.placeholders[1].text_frame
        body.text = spec["bullets"][0]
        for bullet in spec["bullets"][1:]:
            body.add_paragraph().text = bullet
        slide.notes_slide.notes_text_frame.text = spec["notes"]
    ids = [s.slide_id for s in prs.slides]
    p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    p14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
    sections = "".join(
        f'<p14:section name="{name}" id="{{0000000{i}-0000-0000-0000-000000000000}}">'
        "<p14:sldIdLst>"
        + "".join(f'<p14:sldId id="{ids[n - 1]}"/>' for n in numbers)
        + "</p14:sldIdLst></p14:section>"
        for i, (name, numbers) in enumerate(DECK_SECTIONS.items(), 1)
    )
    ext = (
        f'<p:extLst xmlns:p="{p}"><p:ext uri="{{521415D9-36F7-43E2-AB2F-B90AF26B5E84}}">'
        f'<p14:sectionLst xmlns:p14="{p14}">{sections}</p14:sectionLst></p:ext></p:extLst>'
    )
    prs.part._element.append(etree.fromstring(ext))
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def scanned_pdf(lines: list[str]) -> bytes:
    """An image-only PDF (no text layer): large rendered text, as a scanner would produce."""
    import io

    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("L", (1700, 2200), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=64)
    y = 200
    for line in lines:
        draw.text((150, y), line, fill=0, font=font)
        y += 140
    out = io.BytesIO()
    image.save(out, format="PDF", resolution=200)
    return out.getvalue()
