"""Deep health checks (Phase 1): one real round trip per external service.

Each check returns a short detail string on success and raises on failure. `run_checks` runs them in
parallel, times each one, and turns failures into results whose detail is scrubbed of secret values.
A missing setting is reported by its environment variable name only, never its value.
Every check cleans up what it writes (B2 object version, temp table, Qdrant collection).
"""

import contextvars
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor

import httpx
from pydantic import BaseModel

from shared.config import Settings

TIMEOUT_S = 20.0
HEALTH_TEXT = "deephold health check"
_DB_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S+", re.IGNORECASE)
log = logging.getLogger("health")


class CheckResult(BaseModel):
    name: str
    ok: bool
    latency_ms: int
    detail: str = ""


class NotConfiguredError(Exception):
    pass


def _require(settings: Settings, *fields: str) -> None:
    missing = [f.upper() for f in fields if not getattr(settings, f)]
    if missing:
        raise NotConfiguredError("not configured: " + ", ".join(missing))


def _secret(settings: Settings, field: str) -> str:
    value = getattr(settings, field)
    return str(value.get_secret_value())


def scrub(message: str, secrets: list[str]) -> str:
    # Longest first, so a full URL is replaced before the password inside it.
    for value in sorted(secrets, key=len, reverse=True):
        message = message.replace(value, "***")
    message = _DB_URL.sub("postgresql://***", message)
    return message[:300]


def _cleanup(what: str, fn: Callable[[], object]) -> None:
    """Run a cleanup step; log a failure instead of hiding the check's real error."""
    try:
        fn()
    except Exception as exc:
        log.warning(
            "health cleanup failed", extra={"fields": {"what": what, "error": type(exc).__name__}}
        )


# --- individual checks -------------------------------------------------------------------------


def check_b2(settings: Settings) -> str:
    _require(settings, "b2_endpoint", "b2_bucket", "b2_key_id", "b2_application_key")
    import boto3
    from botocore.config import Config

    endpoint = settings.b2_endpoint or ""
    if not endpoint.startswith("http"):
        endpoint = f"https://{endpoint}"
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.b2_key_id,
        aws_secret_access_key=_secret(settings, "b2_application_key"),
        config=Config(
            connect_timeout=10,
            read_timeout=TIMEOUT_S,
            retries={"max_attempts": 1},
            # B2 does not accept the newer default checksum headers.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    bucket = settings.b2_bucket
    key = f"{settings.app_env}/health/{uuid.uuid4().hex}.txt"
    body = HEALTH_TEXT.encode()
    put = client.put_object(Bucket=bucket, Key=key, Body=body)
    try:
        got = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        if got != body:
            raise RuntimeError("read-back mismatch")
    finally:
        # Delete the exact version so B2 keeps no hidden copies.
        version = put.get("VersionId")
        extra = {"VersionId": version} if version else {}
        _cleanup("b2 object", lambda: client.delete_object(Bucket=bucket, Key=key, **extra))
    return f"put/get/delete {key}"


def check_neon(settings: Settings) -> str:
    _require(settings, "database_url")
    import psycopg

    # prepare_threshold=None: Neon's pooled endpoint (PgBouncer) does not keep prepared statements.
    with psycopg.connect(
        _secret(settings, "database_url"), connect_timeout=10, prepare_threshold=None
    ) as conn:
        row = conn.execute("SELECT 1").fetchone()
        if row is None or row[0] != 1:
            raise RuntimeError("SELECT 1 returned no row")
        with conn.transaction():
            conn.execute(
                "CREATE TEMP TABLE health_scratch"
                " (id uuid PRIMARY KEY, at timestamptz DEFAULT now()) ON COMMIT DROP"
            )
            rid = uuid.uuid4()
            conn.execute("INSERT INTO health_scratch (id) VALUES (%s)", (rid,))
            count = conn.execute(
                "SELECT count(*) FROM health_scratch WHERE id = %s", (rid,)
            ).fetchone()
            if count is None or count[0] != 1:
                raise RuntimeError("scratch table read-back failed")
        has_alembic = conn.execute("SELECT to_regclass('public.alembic_version')").fetchone()
        revision = "not run"
        if has_alembic and has_alembic[0]:
            current = conn.execute("SELECT version_num FROM alembic_version").fetchone()
            revision = current[0] if current else "empty"
    return f"select 1, scratch table ok, alembic {revision}"


def check_qdrant(settings: Settings) -> str:
    _require(settings, "qdrant_url", "qdrant_api_key")
    from qdrant_client import QdrantClient, models

    client = QdrantClient(
        url=settings.qdrant_url,
        api_key=_secret(settings, "qdrant_api_key"),
        timeout=int(TIMEOUT_S),
        cloud_inference=True,  # BM25 sparse vectors are computed server-side by Qdrant
    )
    name = f"{settings.app_env}_health_{uuid.uuid4().hex[:8]}"
    dense = [0.1, 0.2, 0.3, 0.4]
    try:
        # Inside try: a client-side timeout can still leave the collection created on the server.
        client.create_collection(
            collection_name=name,
            vectors_config={"dense": models.VectorParams(size=4, distance=models.Distance.COSINE)},
            sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        client.upsert(
            collection_name=name,
            points=[
                models.PointStruct(
                    id=1,
                    vector={
                        "dense": dense,
                        "bm25": models.Document(text=HEALTH_TEXT, model="qdrant/bm25"),
                    },
                    payload={"kind": "health"},
                )
            ],
            wait=True,
        )
        result = client.query_points(
            collection_name=name,
            prefetch=[
                models.Prefetch(query=dense, using="dense", limit=5),
                models.Prefetch(
                    query=models.Document(text="health check", model="qdrant/bm25"),
                    using="bm25",
                    limit=5,
                ),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=1,
        )
        if not result.points:
            raise RuntimeError("hybrid query returned no points")
    finally:
        _cleanup("qdrant collection", lambda: client.delete_collection(collection_name=name))
    return f"{name}: upsert, hybrid dense+bm25 RRF query, delete"


def check_voyage(settings: Settings) -> str:
    _require(settings, "voyage_api_key")
    response = httpx.post(
        "https://api.voyageai.com/v1/embeddings",
        headers={"Authorization": f"Bearer {_secret(settings, 'voyage_api_key')}"},
        json={"input": [HEALTH_TEXT], "model": settings.voyage_model, "input_type": "query"},
        timeout=TIMEOUT_S,
    )
    response.raise_for_status()
    body = response.json()
    dim = len(body["data"][0]["embedding"])
    tokens = body.get("usage", {}).get("total_tokens", "?")
    return f"{settings.voyage_model}: dim {dim}, {tokens} tokens"


def check_groq(settings: Settings) -> str:
    _require(settings, "groq_api_key")
    response = httpx.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {_secret(settings, 'groq_api_key')}"},
        json={
            "model": settings.groq_model,
            "messages": [
                {"role": "system", "content": "Reply with a JSON object only."},
                {"role": "user", "content": 'Return exactly {"ok": true}'},
            ],
            "response_format": {"type": "json_object"},
            "reasoning_effort": "low",
            "max_completion_tokens": 300,
        },
        timeout=TIMEOUT_S,
    )
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    if json.loads(content).get("ok") is not True:
        raise RuntimeError("unexpected JSON reply")
    return f"{settings.groq_model}: JSON completion ok"


def check_llamaparse(settings: Settings) -> str:
    """Key check only: an authenticated, credit-free call (parsing is tested by Phase 4)."""
    _require(settings, "llama_cloud_api_key")
    response = httpx.get(
        "https://api.cloud.llamaindex.ai/api/v1/projects",
        headers={"Authorization": f"Bearer {_secret(settings, 'llama_cloud_api_key')}"},
        timeout=TIMEOUT_S,
    )
    response.raise_for_status()
    projects = response.json()
    if not isinstance(projects, list):
        raise RuntimeError("unexpected projects reply")
    return f"key accepted, {len(projects)} project(s)"


def service_checks(settings: Settings) -> dict[str, Callable[[], str]]:
    """Every external store and API. The worker runs all of them (it uses all of them)."""
    return {
        "b2": lambda: check_b2(settings),
        "neon": lambda: check_neon(settings),
        "qdrant": lambda: check_qdrant(settings),
        "voyage": lambda: check_voyage(settings),
        "groq": lambda: check_groq(settings),
        "llamaparse": lambda: check_llamaparse(settings),
    }


# Least privilege (D-018): the API holds keys only for services it calls. Voyage joins in
# Phase 5 (query embeddings); Groq (tagging) and LlamaParse (parsing) are worker-only.
API_SERVICES = ("b2", "neon", "qdrant", "voyage")  # Voyage for query embeddings (Phase 5)


# --- runner ------------------------------------------------------------------------------------


def _timed(name: str, fn: Callable[[], str], secrets: list[str]) -> CheckResult:
    start = time.perf_counter()
    try:
        detail, ok = fn(), True
    except NotConfiguredError as exc:
        detail, ok = str(exc), False
    except Exception as exc:
        detail, ok = f"{type(exc).__name__}: {exc}", False
    latency = int((time.perf_counter() - start) * 1000)
    return CheckResult(name=name, ok=ok, latency_ms=latency, detail=scrub(detail, secrets))


def run_checks(checks: Mapping[str, Callable[[], str]], secrets: list[str]) -> list[CheckResult]:
    """Run all checks in parallel; each thread keeps the caller's request_id context."""
    with ThreadPoolExecutor(max_workers=max(1, len(checks))) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, _timed, name, fn, secrets)
            for name, fn in checks.items()
        ]
        return [f.result() for f in futures]
