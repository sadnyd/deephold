"""Qdrant collections for search (D-040): `{env}_chunks` and `{env}_files`.

Both hold a `dense` vector (Voyage, 1024-d, cosine, int8 quantised in RAM, originals on disk) and a
`bm25` sparse vector computed server-side by Qdrant Cloud Inference. Only the latest live version
of each file is indexed. Payload carries what scope filters and results need.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from shared.config import Settings

DIMS = 1024
BM25_MODEL = "qdrant/bm25"
_NS = uuid.UUID("6f1c3b0e-7d1a-4c55-9a0e-2f4e5d6c7b8a")

KEYWORD_INDEXES = ("workspace", "doc_id", "type", "folders", "unit_kind", "chunk_id")


def collection_names(env: str) -> tuple[str, str]:
    return f"{env}_chunks", f"{env}_files"


def point_id(doc_id: str, chunk_id: str | None = None) -> str:
    return str(uuid.uuid5(_NS, f"{doc_id}:{chunk_id or 'file'}"))


def folders(path: str) -> list[str]:
    """Every ancestor folder of a file path, each ending in '/': '/a/b/c.pdf' -> ['/', '/a/',
    '/a/b/']."""
    parts = path.lower().split("/")[1:-1]  # lower case: scope globs match case-insensitively
    out = ["/"]
    for i in range(len(parts)):
        out.append("/" + "/".join(parts[: i + 1]) + "/")
    return out


def file_type(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


@dataclass(frozen=True)
class ScopeFilter:
    """What the Qdrant filter needs; built from `Scope` by the search service."""

    workspace: str
    doc_ids: Sequence[str] | None = None
    types: Sequence[str] | None = None
    folders: Sequence[str] | None = None  # any-of folder prefixes (from `/x/**` globs)


@dataclass(frozen=True)
class Point:
    id: str
    dense: list[float]
    text: str  # BM25 input
    payload: dict[str, Any]


@dataclass(frozen=True)
class Scored:
    id: str
    score: float
    payload: dict[str, Any]


class VectorStore:
    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self.chunks, self.files = collection_names(settings.app_env)
        if client is None:
            if not settings.qdrant_url or settings.qdrant_api_key is None:
                raise RuntimeError("Qdrant not configured: QDRANT_URL, QDRANT_API_KEY")
            from qdrant_client import QdrantClient

            client = QdrantClient(
                url=settings.qdrant_url,
                api_key=settings.qdrant_api_key.get_secret_value(),
                timeout=30,
                cloud_inference=True,
            )
        self.client = client
        self._ready: set[str] = set()

    # --- collections ---------------------------------------------------------------------

    def ensure(self, name: str) -> None:
        if name in self._ready:
            return
        from qdrant_client import models

        if not self.client.collection_exists(name):
            self.client.create_collection(
                collection_name=name,
                vectors_config={
                    "dense": models.VectorParams(
                        size=DIMS, distance=models.Distance.COSINE, on_disk=True
                    )
                },
                sparse_vectors_config={
                    "bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
                quantization_config=models.ScalarQuantization(
                    scalar=models.ScalarQuantizationConfig(
                        type=models.ScalarType.INT8, always_ram=True
                    )
                ),
            )
            for field in KEYWORD_INDEXES:
                self.client.create_payload_index(
                    collection_name=name,
                    field_name=field,
                    field_schema=models.PayloadSchemaType.KEYWORD,
                )
            self.client.create_payload_index(
                collection_name=name,
                field_name="deleted",
                field_schema=models.PayloadSchemaType.BOOL,
            )
            self.client.create_payload_index(
                collection_name=name,
                field_name="version",
                field_schema=models.PayloadSchemaType.INTEGER,
            )
        self._ready.add(name)

    # --- writes --------------------------------------------------------------------------

    def upsert(self, name: str, points: list[Point], batch: int = 64) -> None:
        from qdrant_client import models

        self.ensure(name)
        for i in range(0, len(points), batch):
            self.client.upsert(
                collection_name=name,
                points=[
                    models.PointStruct(
                        id=p.id,
                        vector={
                            "dense": p.dense,
                            "bm25": models.Document(text=p.text, model=BM25_MODEL),
                        },
                        payload=p.payload,
                    )
                    for p in points[i : i + batch]
                ],
                wait=True,
            )

    def delete_stale(self, doc_id: str, keep_chunk_ids: list[str]) -> None:
        """After the new points are written: drop the file's chunk points that are not in the
        new set (older versions, or an earlier chunking of this version). The file point has a
        fixed id and was overwritten."""
        from qdrant_client import models

        self.ensure(self.chunks)
        doc = models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))
        keep = models.FieldCondition(key="chunk_id", match=models.MatchAny(any=keep_chunk_ids))
        self.client.delete(
            collection_name=self.chunks,
            points_selector=models.FilterSelector(
                filter=models.Filter(must=[doc], must_not=[keep] if keep_chunk_ids else [])
            ),
            wait=True,
        )

    def set_deleted(self, doc_id: str, deleted: bool) -> None:
        from qdrant_client import models

        for name in (self.chunks, self.files):
            self.ensure(name)
            self.client.set_payload(
                collection_name=name,
                payload={"deleted": deleted},
                points=models.Filter(
                    must=[
                        models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))
                    ]
                ),
                wait=True,
            )

    def vectors(self, name: str, ids: list[str]) -> dict[str, list[float]]:
        """Dense vectors of existing points (to index a deduplicated copy without Voyage)."""
        self.ensure(name)
        out: dict[str, list[float]] = {}
        for i in range(0, len(ids), 256):
            for rec in self.client.retrieve(
                collection_name=name, ids=ids[i : i + 256], with_vectors=["dense"]
            ):
                vec = rec.vector.get("dense") if isinstance(rec.vector, dict) else None
                if isinstance(vec, list) and vec and isinstance(vec[0], float):
                    out[str(rec.id)] = [x for x in vec if isinstance(x, float)]
        return out

    # --- search --------------------------------------------------------------------------

    @staticmethod
    def qdrant_filter(scope: ScopeFilter) -> Any:
        from qdrant_client import models

        must: list[Any] = [
            models.FieldCondition(key="workspace", match=models.MatchValue(value=scope.workspace))
        ]
        if scope.doc_ids is not None:
            must.append(
                models.FieldCondition(key="doc_id", match=models.MatchAny(any=list(scope.doc_ids)))
            )
        if scope.types:
            must.append(
                models.FieldCondition(key="type", match=models.MatchAny(any=list(scope.types)))
            )
        if scope.folders:
            must.append(
                models.FieldCondition(key="folders", match=models.MatchAny(any=list(scope.folders)))
            )
        return models.Filter(
            must=must,
            must_not=[models.FieldCondition(key="deleted", match=models.MatchValue(value=True))],
        )

    def search_dense(
        self, name: str, vector: list[float], scope: ScopeFilter, limit: int
    ) -> list[Scored]:
        self.ensure(name)
        res = self.client.query_points(
            collection_name=name,
            query=vector,
            using="dense",
            query_filter=self.qdrant_filter(scope),
            limit=limit,
            with_payload=True,
        )
        return [Scored(str(p.id), float(p.score), p.payload or {}) for p in res.points]

    def search_bm25(self, name: str, text: str, scope: ScopeFilter, limit: int) -> list[Scored]:
        from qdrant_client import models

        self.ensure(name)
        res = self.client.query_points(
            collection_name=name,
            query=models.Document(text=text, model=BM25_MODEL),
            using="bm25",
            query_filter=self.qdrant_filter(scope),
            limit=limit,
            with_payload=True,
        )
        return [Scored(str(p.id), float(p.score), p.payload or {}) for p in res.points]

    def best_per_doc(
        self, name: str, query: list[float] | str, scope: ScopeFilter, limit: int
    ) -> dict[str, Scored]:
        """The best point per `doc_id`: `query` is a dense vector, or text for BM25."""
        from qdrant_client import models

        self.ensure(name)
        dense = isinstance(query, list)
        res = self.client.query_points_groups(
            collection_name=name,
            group_by="doc_id",
            query=(
                query if isinstance(query, list) else models.Document(text=query, model=BM25_MODEL)
            ),
            using="dense" if dense else "bm25",
            query_filter=self.qdrant_filter(scope),
            limit=limit,
            group_size=1,
            with_payload=True,
        )
        return {
            str(g.id): Scored(str(g.hits[0].id), float(g.hits[0].score), g.hits[0].payload or {})
            for g in res.groups
            if g.hits
        }


_stores: dict[int, VectorStore] = {}


def sync_deleted_flag(settings: Settings, doc_id: str, deleted: bool) -> None:
    """Best effort after a soft delete/restore in Neon: flip `deleted` on the file's points so
    searches filter them inside Qdrant. Search results are also checked against Neon, so a miss
    here never shows a deleted file."""
    import logging

    if not settings.qdrant_url or settings.qdrant_api_key is None:
        return
    try:
        store = _stores.get(id(settings))
        if store is None:
            store = _stores[id(settings)] = VectorStore(settings)
        store.set_deleted(doc_id, deleted)
    except Exception as exc:
        logging.getLogger("shared.vectors").warning(
            "could not update the search index",
            extra={"fields": {"doc_id": doc_id, "error": type(exc).__name__}},
        )
