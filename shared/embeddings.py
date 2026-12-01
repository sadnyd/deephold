"""Voyage embeddings (D-040): batching, a process-wide rate limiter, retry on 429, and a Neon
cache for query embeddings (repeated questions cost no Voyage call).

Accounts without a payment method are limited to a few requests and ~10K tokens per minute; the
limits are settings (`VOYAGE_RPM`, `VOYAGE_TPM`) so they can be raised when the account allows.
"""

import hashlib
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Literal

import httpx

URL = "https://api.voyageai.com/v1/embeddings"
DIMS = 1024
MAX_BATCH = 128
HTTP_TIMEOUT_S = 60.0
RETRIES_429 = 4

InputType = Literal["document", "query"]


class EmbeddingError(Exception):
    def __init__(self, message: str, rate_limited: bool = False) -> None:
        super().__init__(message)
        self.rate_limited = rate_limited


def estimate_tokens(text: str) -> int:
    """Conservative (Voyage's tokenizer counts fewer for English; more for some scripts)."""
    return max(1, len(text) // 3)


class RateLimiter:
    """Sliding one-minute window over requests and tokens; `acquire` blocks until both fit."""

    def __init__(
        self,
        rpm: int,
        tpm: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rpm, self.tpm = rpm, tpm
        self._clock, self._sleep = clock, sleep
        self._events: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def acquire(self, tokens: int, max_wait_s: float | None = None) -> bool:
        tokens = min(tokens, self.tpm)
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                while self._events and now - self._events[0][0] >= 60:
                    self._events.popleft()
                used = sum(t for _, t in self._events)
                if len(self._events) < self.rpm and used + tokens <= self.tpm:
                    self._events.append((now, tokens))
                    return True
                wait = 60 - (now - self._events[0][0]) + 0.05 if self._events else 0.5
            if max_wait_s is not None and waited + wait > max_wait_s:
                return False
            self._sleep(wait)
            waited += wait


_limiters: dict[tuple[int, int], RateLimiter] = {}


def shared_limiter(rpm: int, tpm: int) -> RateLimiter:
    key = (rpm, tpm)
    if key not in _limiters:
        _limiters[key] = RateLimiter(rpm, tpm)
    return _limiters[key]


def batches(texts: list[str], tpm: int) -> list[list[int]]:
    """Index batches of at most MAX_BATCH texts and ~90 % of a minute's tokens."""
    limit = max(1, int(tpm * 0.9))
    out: list[list[int]] = []
    cur: list[int] = []
    size = 0
    for i, text in enumerate(texts):
        t = estimate_tokens(text)
        if cur and (len(cur) >= MAX_BATCH or size + t > limit):
            out.append(cur)
            cur, size = [], 0
        cur.append(i)
        size += t
    if cur:
        out.append(cur)
    return out


class VoyageClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        limiter: RateLimiter,
        dims: int = DIMS,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model, self.dims, self.limiter = model, dims, limiter
        self._sleep = sleep
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=HTTP_TIMEOUT_S,
            transport=transport,
        )

    def _call(
        self, texts: list[str], input_type: InputType, retries: int = RETRIES_429
    ) -> list[list[float]]:
        body = {
            "input": texts,
            "model": self.model,
            "input_type": input_type,
            "output_dimension": self.dims,
        }
        for attempt in range(retries + 1):
            try:
                response = self._http.post(URL, json=body)
            except httpx.HTTPError as exc:
                raise EmbeddingError(f"Voyage unreachable ({type(exc).__name__})") from exc
            if response.status_code == 429 and attempt < retries:
                self._sleep(20 * (attempt + 1))
                continue
            if response.status_code == 429:
                raise EmbeddingError("Voyage rate limit", rate_limited=True)
            if response.status_code >= 400:
                raise EmbeddingError(f"Voyage error: HTTP {response.status_code}")
            data = response.json().get("data") or []
            vectors = [d["embedding"] for d in sorted(data, key=lambda d: d["index"])]
            if len(vectors) != len(texts) or any(len(v) != self.dims for v in vectors):
                raise EmbeddingError("Voyage returned unexpected vectors")
            return vectors
        raise EmbeddingError("Voyage rate limit", rate_limited=True)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """One rate-limited call (the caller keeps it within one batch)."""
        self.limiter.acquire(sum(estimate_tokens(t) for t in texts))
        return self._call(texts, "document")

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = [[] for _ in texts]
        for idx in batches(texts, self.limiter.tpm):
            for i, vec in zip(idx, self.embed_batch([texts[i] for i in idx]), strict=True):
                out[i] = vec
        return out

    def embed_query(self, text: str, max_wait_s: float = 25.0) -> list[float]:
        """No retries on 429: an agent is waiting; the caller falls back to BM25."""
        if not self.limiter.acquire(estimate_tokens(text), max_wait_s=max_wait_s):
            raise EmbeddingError("Voyage rate limit (local)", rate_limited=True)
        return self._call([text], "query", retries=0)[0]


def text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class EmbeddingCache:
    """Embeddings in Neon (`embedding_cache`), keyed by model, dims, input type and text hash.
    Queries: repeated questions cost no Voyage call. Documents: a retried index job resumes
    where it stopped instead of paying for every chunk again."""

    def __init__(self, database_url: str) -> None:
        self._url = database_url

    def get_many(
        self, model: str, dims: int, input_type: InputType, texts: list[str]
    ) -> dict[str, list[float]]:
        from shared.db import statement

        keys = sorted({text_key(t) for t in texts})
        if not keys:
            return {}
        with statement(self._url) as cur:
            cur.execute(
                "SELECT text_sha256, vector FROM embedding_cache WHERE model = %(m)s"
                " AND dims = %(d)s AND input_type = %(t)s AND text_sha256 = ANY(%(h)s)",
                {"m": model, "d": dims, "t": input_type, "h": keys},
            )
            return {r["text_sha256"]: [float(x) for x in r["vector"]] for r in cur.fetchall()}

    def put_many(
        self, model: str, dims: int, input_type: InputType, items: list[tuple[str, list[float]]]
    ) -> None:
        from shared.db import statement

        if not items:
            return
        with statement(self._url) as cur:
            cur.executemany(
                "INSERT INTO embedding_cache (model, dims, input_type, text_sha256, vector)"
                " VALUES (%(m)s, %(d)s, %(t)s, %(h)s, %(v)s) ON CONFLICT DO NOTHING",
                [
                    {"m": model, "d": dims, "t": input_type, "h": text_key(text), "v": vec}
                    for text, vec in items
                ],
            )

    def get(self, model: str, dims: int, text: str) -> list[float] | None:
        return self.get_many(model, dims, "query", [text]).get(text_key(text))

    def put(self, model: str, dims: int, text: str, vector: list[float]) -> None:
        self.put_many(model, dims, "query", [(text, vector)])


QueryCache = EmbeddingCache  # query use, kept for readability at call sites


class CachedEmbedder:
    """Document embeddings through the cache, saved after every Voyage batch."""

    def __init__(self, client: VoyageClient, cache: EmbeddingCache) -> None:
        self.client, self.cache = client, cache

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        model, dims = self.client.model, self.client.dims
        found = self.cache.get_many(model, dims, "document", texts)
        missing = [i for i, t in enumerate(texts) if text_key(t) not in found]
        sub = [texts[i] for i in missing]
        for idx in batches(sub, self.client.limiter.tpm):
            part = [sub[i] for i in idx]
            vectors = self.client.embed_batch(part)
            self.cache.put_many(model, dims, "document", list(zip(part, vectors, strict=True)))
            for text, vec in zip(part, vectors, strict=True):
                found[text_key(text)] = vec
        return [found[text_key(t)] for t in texts]
