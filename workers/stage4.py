"""Stage 4 (`chunk`, D-040): structure-aware chunks with a contextual header.

Rules: a chunk never spans units; blocks are merged in reading order up to `TARGET_TOKENS`; a
heading starts a new chunk; a slide is one chunk unless it is over `MAX_TOKENS`; one block over
`MAX_TOKENS` is split at sentence boundaries (tables by rows, header repeated) into pieces with
character offsets. Chunk text is not stored: `chunk_text` rebuilds it from the blocks.

Pure functions only (no I/O); the job runner loads blocks and stores the result.
"""

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any

TARGET_TOKENS = 350
MAX_TOKENS = 512
MAX_HEADER_CHARS = 300


@dataclass(frozen=True)
class SrcUnit:
    ord: int
    unit_id: str
    kind: str
    title: str | None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SrcBlock:
    unit_ord: int
    block_no: int
    seq: int
    kind: str
    text: str
    section_label: str | None = None


@dataclass
class Chunk:
    chunk_id: str
    ord: int
    unit_ord: int
    unit_id: str
    block_from: int
    block_to: int
    seq_from: int
    seq_to: int
    context_header: str
    text: str
    char_from: int | None = None
    char_to: int | None = None

    @property
    def tokens(self) -> int:
        return tokens(self.text)

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def embed_text(self) -> str:
        return f"{self.context_header}\n\n{self.text}"


def tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


def unit_label(unit: SrcUnit) -> str:
    kind, _, number = unit.unit_id.partition(":")
    if kind == "section":
        return unit.title or ("preamble" if number == "0" else f"section {number}")
    label = f"{kind} {number}"
    name = unit.title or (unit.meta or {}).get("sheet_name")
    return f"{label}: {name}" if name else label


def context_header(file_title: str, unit: SrcUnit, section: str | None) -> str:
    parts: list[str] = []
    label = unit_label(unit)
    if section and label.endswith(section.split(" > ")[-1]):
        section = " > ".join(section.split(" > ")[:-1]) or None  # the unit's own title
    for part in (file_title, section, label):
        part = " ".join((part or "").split())
        if part and part not in parts and not any(part in p for p in parts):
            parts.append(part)
    return " > ".join(parts)[:MAX_HEADER_CHARS]


_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")


def _pack(bounds: list[tuple[int, int]], limit: int) -> list[tuple[int, int]]:
    """Pack consecutive [start, end) spans into ranges of at most `limit` characters; a span
    longer than the limit is cut into fixed pieces."""
    pieces: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = None
    for start, end in bounds:
        while end - start > limit:  # one very long sentence or row
            if cur:
                pieces.append(cur)
                cur = None
            pieces.append((start, start + limit))
            start += limit
        if cur and end - cur[0] > limit:
            pieces.append(cur)
            cur = None
        cur = (cur[0], end) if cur else (start, end)
    if cur:
        pieces.append(cur)
    return pieces


def table_header(text: str) -> str:
    """The header and separator lines of a Markdown table block."""
    lines = text.split("\n")
    return "\n".join(lines[:2]) if len(lines) > 2 else ""


def split_text(text: str, kind: str) -> list[tuple[int, int]]:
    """Character ranges of pieces of at most MAX_TOKENS. Tables split between rows; the header
    is not inside later ranges (`chunk_text` puts it back)."""
    limit = MAX_TOKENS * 4
    if len(text) <= limit:
        return [(0, len(text))]
    if kind == "table" and table_header(text):
        header = table_header(text)
        rows, pos = [], len(header) + 1
        for line in text[pos:].split("\n"):
            rows.append((pos, pos + len(line)))
            pos += len(line) + 1
        pieces = _pack(rows, limit - len(header) - 1)
        return [(0, pieces[0][1]), *pieces[1:]] if pieces else [(0, len(text))]
    bounds, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        bounds.append((start, m.start()))
        start = m.end()
    bounds.append((start, len(text)))
    return _pack([b for b in bounds if b[1] > b[0]], limit)


def _chunk_id(doc_id: str, version: int, unit_ord: int, block_from: int, char_from: int) -> str:
    raw = f"{doc_id}|{version}|{unit_ord}|{block_from}|{char_from}".encode()
    return "c_" + hashlib.sha256(raw).hexdigest()[:16]


def piece_text(text: str, kind: str, char_from: int, char_to: int) -> str:
    piece = text[char_from:char_to]
    header = table_header(text) if kind == "table" else ""
    return f"{header}\n{piece}" if header and char_from > 0 else piece


def build_chunks(
    doc_id: str,
    version: int,
    file_title: str,
    units: list[SrcUnit],
    blocks: list[SrcBlock],
) -> list[Chunk]:
    by_unit: dict[int, list[SrcBlock]] = {}
    for b in sorted(blocks, key=lambda b: b.seq):
        by_unit.setdefault(b.unit_ord, []).append(b)
    out: list[Chunk] = []

    def emit(unit: SrcUnit, group: list[SrcBlock], piece: tuple[int, int] | None = None) -> None:
        first, last = group[0], group[-1]
        text = (
            "\n\n".join(b.text for b in group)
            if piece is None
            else piece_text(first.text, first.kind, *piece)
        )
        section = next((b.section_label for b in reversed(group) if b.section_label), None)
        out.append(
            Chunk(
                chunk_id=_chunk_id(
                    doc_id, version, unit.ord, first.block_no, piece[0] if piece else 0
                ),
                ord=len(out) + 1,
                unit_ord=unit.ord,
                unit_id=unit.unit_id,
                block_from=first.block_no,
                block_to=last.block_no,
                seq_from=first.seq,
                seq_to=last.seq,
                context_header=context_header(file_title, unit, section),
                text=text,
                char_from=piece[0] if piece else None,
                char_to=piece[1] if piece else None,
            )
        )

    for unit in sorted(units, key=lambda u: u.ord):
        group: list[SrcBlock] = []
        size = 0
        slide = unit.kind == "slide"
        for b in by_unit.get(unit.ord, []):
            t = tokens(b.text)
            only_headings = bool(group) and all(g.kind == "heading" for g in group)
            if t > MAX_TOKENS:
                # Headings waiting in front of a long block live on in its pieces' headers.
                if group and not only_headings:
                    emit(unit, group)
                group, size = [], 0
                for piece in split_text(b.text, b.kind):
                    emit(unit, [b], piece)
                continue
            starts_section = b.kind == "heading" and group and not only_headings and not slide
            too_big = group and size + t > (MAX_TOKENS if slide or only_headings else TARGET_TOKENS)
            if starts_section or too_big:
                emit(unit, group)
                group, size = [], 0
            group.append(b)
            size += t
        if group:
            emit(unit, group)
    return out


def chunk_text(chunk: dict[str, Any], blocks: list[dict[str, Any]]) -> str:
    """Rebuild a stored chunk's text from its unit's block rows (`seq`, `kind`, `text`)."""
    inside = sorted(
        (b for b in blocks if chunk["seq_from"] <= b["seq"] <= chunk["seq_to"]),
        key=lambda b: b["seq"],
    )
    if chunk.get("char_from") is not None and len(inside) == 1:
        b = inside[0]
        return piece_text(str(b["text"]), str(b["kind"]), chunk["char_from"], chunk["char_to"])
    return "\n\n".join(str(b["text"]) for b in inside)
