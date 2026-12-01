"""Stage 5 (`index`, D-040): embed chunks with Voyage and upsert them, plus one file point, into
Qdrant for the version and each live deduplicated copy (copies reuse the vectors). Old versions'
points are removed after the new ones are written.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

from shared.vectors import Point, file_type, folders, point_id
from workers.stage4 import SrcUnit, chunk_text, unit_label

FILE_EXCERPT_CHARS = 8000
SNIPPET_STORE_CHARS = 4000


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...


class Store(Protocol):
    chunks: str
    files: str

    def upsert(self, name: str, points: list[Point]) -> None: ...

    def delete_stale(self, doc_id: str, keep_chunk_ids: list[str]) -> None: ...

    def vectors(self, name: str, ids: list[str]) -> dict[str, list[float]]: ...


@dataclass
class IndexInput:
    title: str
    units: list[dict[str, Any]]
    blocks: list[dict[str, Any]]
    chunks: list[dict[str, Any]]
    files: list[dict[str, Any]]  # the version itself and its live copies (latest versions only)
    extra: dict[str, Any] = field(default_factory=dict)


def file_text(data: IndexInput) -> str:
    """What the file-level point is built from: title, headings and the start of the text."""
    headings = [str(b["text"]) for b in data.blocks if b["kind"] == "heading"][:60]
    body: list[str] = []
    size = 0
    for b in data.blocks:
        if b["kind"] == "heading":
            continue
        body.append(str(b["text"]))
        size += len(body[-1])
        if size > FILE_EXCERPT_CHARS:
            break
    return "\n".join([data.title, *headings, "", *body])[:FILE_EXCERPT_CHARS]


def run_index(
    doc_id: str,
    version: int,
    data: IndexInput,
    embed: Embedder,
    store: Store,
    reuse_from: str | None = None,
) -> int:
    """Embed and write the points for every target file in `data.files`. With `reuse_from`
    (a deduplicated copy's source doc_id), vectors are copied from the source's points when they
    are all there, so no Voyage call is made. Returns chunk points written for `doc_id`."""
    targets = data.files  # empty when the file was deleted or superseded meanwhile
    if not targets:
        return 0
    units = {u["ord"]: u for u in data.units}
    by_unit: dict[int, list[dict[str, Any]]] = {}
    for b in data.blocks:
        by_unit.setdefault(b["unit_ord"], []).append(b)
    plain = [chunk_text(c, by_unit.get(c["unit_ord"], [])) for c in data.chunks]
    texts = [f"{c['context_header']}\n\n{t}" for c, t in zip(data.chunks, plain, strict=True)]
    summary = file_text(data)
    vectors: list[list[float]] | None = None
    if reuse_from is not None:
        ids = [point_id(reuse_from, c["chunk_id"]) for c in data.chunks]
        found = store.vectors(store.chunks, ids) | store.vectors(
            store.files, [point_id(reuse_from)]
        )
        if all(i in found for i in ids) and point_id(reuse_from) in found:
            vectors = [found[i] for i in ids] + [found[point_id(reuse_from)]]
    if vectors is None:
        vectors = embed.embed_documents([*texts, f"{data.title}\n\n{summary}"])
    chunk_vecs, file_vec = vectors[:-1], vectors[-1]
    written = 0
    for f in targets:
        base = {
            "workspace": f["workspace_id"],
            "doc_id": f["doc_id"],
            "version": f["version"],
            "path": f["path"],
            "name": f["name"],
            "folders": folders(f["path"]),
            "type": file_type(f["name"]),
            "deleted": False,
        }
        points = []
        for c, text, body, vec in zip(data.chunks, texts, plain, chunk_vecs, strict=True):
            unit = units[c["unit_ord"]]
            src_unit = SrcUnit(
                unit["ord"], unit["unit_id"], unit["kind"], unit["title"], unit["meta"] or {}
            )
            points.append(
                Point(
                    id=point_id(f["doc_id"], c["chunk_id"]),
                    dense=vec,
                    text=text,
                    payload={
                        **base,
                        "chunk_id": c["chunk_id"],
                        "unit": unit["unit_id"],
                        "unit_kind": unit["kind"],
                        "unit_label": unit_label(src_unit),
                        "block_from": c["block_from"],
                        "block_to": c["block_to"],
                        "char_from": c["char_from"],
                        "char_to": c["char_to"],
                        "context_header": c["context_header"],
                        "text": body[:SNIPPET_STORE_CHARS],
                    },
                )
            )
        store.upsert(store.chunks, points)
        file_point = Point(
            id=point_id(f["doc_id"]),
            dense=file_vec,
            text=summary,
            payload={**base, "title": data.title},
        )
        store.upsert(store.files, [file_point])
        store.delete_stale(f["doc_id"], [c["chunk_id"] for c in data.chunks])
        if f["doc_id"] == doc_id:
            written = len(points)
    return written
