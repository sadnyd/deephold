"""Stage 1 — file metadata (design.md, pipeline table row 1). No parsing; that is Phase 4.

From the stored bytes: the real type (magic bytes, not the extension), page/slide/sheet counts,
embedded title, author and dates, the language of a short text sample, and flags for encryption
and for scans that will need OCR. Pure functions over a local file, so they are unit-tested on
generated samples.

Safety: OOXML parts are read with size caps and parsed with defusedxml; PDF text is sampled from at
most a few pages; anything unreadable raises `UnreadableFile` (not retried).
"""

import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_SAMPLE_CHARS = 20_000
MAX_PART_BYTES = 20 * 1024 * 1024
PDF_SAMPLE_PAGES = 5
OCR_CHARS_PER_PAGE = 25  # below this, a PDF page is probably a scan
SNIFF_BYTES = 64 * 1024
ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")

TEXT_TYPES = {
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "md": "text/markdown",
    "markdown": "text/markdown",
    "json": "application/json",
    "html": "text/html",
    "htm": "text/html",
    "xml": "application/xml",
}
OOXML = {
    "word/document.xml": (
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "ppt/presentation.xml": (
        "pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
    "xl/workbook.xml": (
        "xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
}
IMAGES = [
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
]
NS = {
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "ep": "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties",
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
}


class UnreadableFile(Exception):
    """The bytes cannot be read as the type they claim; retrying will not help."""


def sniff(path: Path, name: str) -> tuple[str, str]:
    """(kind, mime type) from content, using the extension only to refine text and legacy types."""
    with path.open("rb") as fh:
        head = fh.read(SNIFF_BYTES)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if head.startswith(b"%PDF-"):
        return "pdf", "application/pdf"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile:
            return "unknown", "application/octet-stream"
        for part, kind_mime in OOXML.items():
            if part in names:
                return kind_mime
        return "zip", "application/zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole", {
            "doc": "application/msword",
            "xls": "application/vnd.ms-excel",
            "ppt": "application/vnd.ms-powerpoint",
            "msg": "application/vnd.ms-outlook",
        }.get(ext, "application/x-ole-storage")
    for magic, mime in IMAGES:
        if head.startswith(magic):
            return "image", mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "image/webp"
    if _looks_like_text(head):
        return "text", TEXT_TYPES.get(ext, "text/plain")
    return "unknown", "application/octet-stream"


def _looks_like_text(head: bytes) -> bool:
    if not head:
        return True
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as exc:
        # A multi-byte character cut at the sniff boundary is still text.
        return exc.start >= len(head) - 3
    return True


def extract(path: Path, name: str) -> tuple[str, dict[str, Any]]:
    """(detected mime type, file_meta) for a stored file."""
    kind, mime = sniff(path, name)
    meta: dict[str, Any] = {"kind": kind, "encrypted": False, "needs_ocr": False}
    sample = ""
    if kind == "pdf":
        sample = _pdf(path, meta)
    elif kind in {"docx", "pptx", "xlsx"}:
        sample = _ooxml(path, kind, meta)
    elif kind == "ole":
        meta["encrypted"] = _ole_encrypted(path)
    elif kind == "image":
        meta["needs_ocr"] = True
    elif kind == "text":
        sample = _text(path, meta)
    meta["language"] = detect_language(sample)
    return mime, {k: v for k, v in meta.items() if v is not None}


# --- PDF ---------------------------------------------------------------------------------------


def _pdf(path: Path, meta: dict[str, Any]) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            meta["encrypted"] = True
            # Owner-password-only PDFs open with an empty user password.
            if not reader.decrypt(""):
                return ""
        pages = reader.pages
        meta["page_count"] = len(pages)
        info = reader.metadata
        if info is not None:
            meta["title"] = _clean(info.title)
            meta["author"] = _clean(info.author)
            meta["created"] = _date(info.creation_date)
            meta["modified"] = _date(info.modification_date)
        texts = [pages[i].extract_text() or "" for i in range(min(len(pages), PDF_SAMPLE_PAGES))]
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise UnreadableFile(f"pdf could not be read: {type(exc).__name__}") from exc
    sample = "\n".join(texts)
    if texts:
        meta["needs_ocr"] = len(sample.strip()) / len(texts) < OCR_CHARS_PER_PAGE
    return sample[:MAX_SAMPLE_CHARS]


# --- OOXML (docx, pptx, xlsx) ------------------------------------------------------------------


def _read_part(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_PART_BYTES:
        return None  # too big to be worth sampling; a parser handles it in Phase 4
    return zf.read(info)


def _xml(data: bytes | None) -> Any:
    if data is None:
        return None
    from defusedxml.ElementTree import fromstring

    return fromstring(data)


def _ooxml(path: Path, kind: str, meta: dict[str, Any]) -> str:
    from defusedxml import DefusedXmlException

    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            core = _xml(_read_part(zf, "docProps/core.xml"))
            if core is not None:
                meta["title"] = _clean(core.findtext("dc:title", None, NS))
                meta["author"] = _clean(core.findtext("dc:creator", None, NS))
                meta["created"] = _clean(core.findtext("dcterms:created", None, NS))
                meta["modified"] = _clean(core.findtext("dcterms:modified", None, NS))
            app = _xml(_read_part(zf, "docProps/app.xml"))
            if kind == "docx":
                pages = app.findtext("ep:Pages", None, NS) if app is not None else None
                meta["page_count"] = int(pages) if pages and pages.isdigit() else None
                return _xml_text(_read_part(zf, "word/document.xml"))
            if kind == "pptx":
                slides = sorted(
                    (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.sub(r"\D", "", n)),
                )
                meta["slide_count"] = len(slides)
                return " ".join(_xml_text(_read_part(zf, n)) for n in slides[:10])
            workbook = _xml(_read_part(zf, "xl/workbook.xml"))
            sheets = workbook.findall("s:sheets/s:sheet", NS) if workbook is not None else []
            meta["sheet_count"] = len(sheets)
            meta["sheet_names"] = [s.get("name", "") for s in sheets][:50]
            return _xml_text(_read_part(zf, "xl/sharedStrings.xml"))
    except (zipfile.BadZipFile, DefusedXmlException, SyntaxError, ValueError) as exc:
        raise UnreadableFile(f"{kind} could not be read: {type(exc).__name__}") from exc


def _xml_text(data: bytes | None) -> str:
    """Text nodes of an OOXML part (w:t, a:t, t), joined, capped."""
    root = _xml(data)
    if root is None:
        return ""
    parts: list[str] = []
    size = 0
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "t" and el.text:
            parts.append(el.text)
            size += len(el.text)
            if size >= MAX_SAMPLE_CHARS:
                break
    return " ".join(parts)[:MAX_SAMPLE_CHARS]


def _ole_encrypted(path: Path) -> bool:
    """Password-protected Office files are OLE containers holding an `EncryptedPackage` stream."""
    with path.open("rb") as fh:
        data = fh.read(4 * 1024 * 1024)  # the directory sits near the start; never load it all
    return ENCRYPTED_PACKAGE in data


# --- text --------------------------------------------------------------------------------------


def _text(path: Path, meta: dict[str, Any]) -> str:
    lines = 0
    with path.open("rb") as fh:
        for _ in fh:
            lines += 1
    meta["line_count"] = lines
    with path.open("rb") as fh:
        head = fh.read(MAX_SAMPLE_CHARS * 4)
    return head.decode("utf-8-sig", errors="ignore")[:MAX_SAMPLE_CHARS]


# --- helpers -----------------------------------------------------------------------------------


def detect_language(sample: str) -> str | None:
    """ISO 639-1 code of the sample's language, or None if too short or unsure."""
    text = re.sub(r"\s+", " ", sample).strip()
    if len(re.sub(r"[\W\d_]+", "", text)) < 40:
        return None
    from langdetect import DetectorFactory, detect_langs
    from langdetect.lang_detect_exception import LangDetectException

    DetectorFactory.seed = 0  # deterministic
    try:
        best = detect_langs(text[:5000])[0]
    except LangDetectException:
        return None
    return str(best.lang) if best.prob >= 0.7 else None


def _clean(value: object) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:500] or None


def _date(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
