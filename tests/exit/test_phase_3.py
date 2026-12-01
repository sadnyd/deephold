"""Phase 3 exit test (automated part, D-031).

Exit criterion (plan.md, D-032): 20 mixed files upload, API time < 1 s each; an agent lists
them, fuzzy-finds one by a misspelled name, and sees status reach `metadata_extracted`.

CI cannot sign in to AuthKit, so this part drives the real services one layer below HTTP auth:
the upload service (Neon dev + presigned PUT to B2, exactly what the upload page does), the
deployed worker (woken with the internal token) and the catalog queries behind the MCP tools.
The agent part — the same checks through MCP by a signed-in agent — is recorded in
docs/phases/phase-3.md. The HTTP surface is checked here for auth and the upload page.

Each run uses its own folder `/_exit/phase3/<run>/` with unique bytes and soft-deletes it at
the end.
"""

import os
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from shared.blobstore import BlobStore
from shared.catalog import Catalog
from shared.config import Settings
from shared.models import Scope
from shared.uploads import BeginUpload, PostgresUploadDB, UploadResult, UploadService
from tests.samples import Sample, mixed_set

pytestmark = pytest.mark.exit

API_BASE_URL = os.getenv("API_BASE_URL", "").rstrip("/")
WORKER_BASE_URL = os.getenv("WORKER_BASE_URL", "").rstrip("/")
INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN", "")

SETTINGS = Settings()
HAS_STORES = SETTINGS.database_url is not None and SETTINGS.b2_application_key is not None
needs_api = pytest.mark.skipif(not API_BASE_URL, reason="API_BASE_URL not set")
needs_all = pytest.mark.skipif(
    not (HAS_STORES and WORKER_BASE_URL and INTERNAL_API_TOKEN),
    reason="DATABASE_URL, B2_*, WORKER_BASE_URL and INTERNAL_API_TOKEN are required",
)

API_LIMIT_S = 1.0  # begin + confirm, our API's own time (D-032)
PUT_LIMIT_S = 3.0  # client -> B2 transfer of a small file (B2 latency)
PUT_TIMEOUT_S = 15.0  # a PUT stalled this long is retried once
# Like a browser, keep the connection to B2 open between uploads.
B2_HTTP = httpx.Client(timeout=30)
STAGE1_TIMEOUT_S = 240  # includes a cold start of the free Render worker


# --- HTTP surface ------------------------------------------------------------------------------


@needs_api
def test_upload_api_requires_a_token() -> None:
    body = {"path": "/x.txt", "size_bytes": 1, "sha256": "a" * 64}
    begin = httpx.post(f"{API_BASE_URL}/v1/uploads", json=body, timeout=120)
    assert begin.status_code == 401
    assert "resource_metadata=" in begin.headers["www-authenticate"]
    delete = httpx.delete(f"{API_BASE_URL}/v1/files/d_0123456789abcdef", timeout=60)
    assert delete.status_code == 401


@needs_api
def test_upload_page_is_served_with_csp() -> None:
    page = httpx.get(f"{API_BASE_URL}/upload", timeout=120)
    assert page.status_code == 200
    assert "script-src 'self'" in page.headers["content-security-policy"]
    meta = httpx.get(f"{API_BASE_URL}/upload/client-metadata.json", timeout=60).json()
    assert meta["redirect_uris"] == [f"{API_BASE_URL}/upload"]


# --- end to end on the stores ------------------------------------------------------------------


@pytest.fixture(scope="module")
def run() -> Iterator[dict[str, Any]]:
    marker = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    database_url = SETTINGS.database_url.get_secret_value() if SETTINGS.database_url else ""
    state: dict[str, Any] = {
        "folder": f"/_exit/phase3/{marker}",
        "samples": mixed_set(marker),
        "service": UploadService(
            PostgresUploadDB(database_url),
            BlobStore(SETTINGS),
            env=SETTINGS.app_env,
            workspace="default",
            max_bytes=SETTINGS.upload_max_bytes,
        ),
        "catalog": Catalog(database_url),
        "results": {},
    }
    yield state
    # Soft-delete everything this run created (bytes stay; see PROGRESS "Parked").
    for result in state["results"].values():
        try:
            state["catalog"].set_deleted(result.doc_id, "exit-test", True)
        except Exception as exc:  # cleanup must not hide the real failure
            print(f"cleanup failed for {result.doc_id}: {type(exc).__name__}")


STEP_SECONDS: dict[str, list[float]] = {"begin": [], "put": [], "confirm": []}
B2_RETRIES: list[str] = []


def _put_to_b2(name: str, url: str, data: bytes, headers: dict[str, str]) -> httpx.Response:
    """PUT to a presigned URL, retried once on a stall or dropped connection (as the upload page
    does). Safe: the key is fixed, so a repeat overwrites the same bytes."""
    try:
        return B2_HTTP.put(url, content=data, headers=headers, timeout=PUT_TIMEOUT_S)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        B2_RETRIES.append(f"{name}: {type(exc).__name__}")
        return httpx.put(url, content=data, headers=headers, timeout=PUT_TIMEOUT_S)


def _upload(service: UploadService, path: str, sample: Sample) -> UploadResult:
    """Begin → PUT to the presigned B2 URL → confirm: the upload page's sequence."""
    import hashlib

    t0 = time.perf_counter()
    started = service.begin(
        BeginUpload(
            path=path,
            size_bytes=len(sample.data),
            sha256=hashlib.sha256(sample.data).hexdigest(),
            mime_type=None,
        ),
        "exit-test",
    )
    t1 = time.perf_counter()
    STEP_SECONDS["begin"].append(t1 - t0)
    if started.upload is None:
        return started
    put = _put_to_b2(sample.name, started.upload.url, sample.data, started.upload.headers)
    assert put.status_code == 200, f"B2 PUT {put.status_code}: {put.text[:200]}"
    t2 = time.perf_counter()
    STEP_SECONDS["put"].append(t2 - t1)
    confirmed = service.confirm(started.doc_id, started.version)
    STEP_SECONDS["confirm"].append(time.perf_counter() - t2)
    return confirmed


def _neon_rtt_ms() -> float:
    """Median `SELECT 1` time on a pooled connection: explains slow runs from far runners."""
    import statistics

    from shared.db import statement

    url = SETTINGS.database_url.get_secret_value() if SETTINGS.database_url else ""
    samples = []
    for _ in range(5):
        t0 = time.perf_counter()
        with statement(url) as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        samples.append((time.perf_counter() - t0) * 1000)
    return statistics.median(samples)


def _require_uploads(run: dict[str, Any]) -> None:
    missing = [s.name for s in run["samples"] if s.name not in run["results"]]
    if missing:
        pytest.fail(f"the upload test did not finish; {len(missing)} files were not uploaded")


@needs_all
def test_20_mixed_files_upload_in_under_a_second_each(run: dict[str, Any]) -> None:
    """D-032: the API's own time per upload (begin + confirm) is under 1 s; the client's PUT of
    the bytes straight to B2 is B2's latency and gets a looser cap."""
    run["catalog"].list_files(None, "path", 1, None, 500)  # wake Neon before timing
    print(f"neon round trip from this runner: {_neon_rtt_ms():.0f} ms (median of 5)")
    for sample in run["samples"]:
        path = f"{run['folder']}/{sample.name}"
        result = _upload(run["service"], path, sample)
        assert result.outcome == "confirmed", (sample.name, result.outcome)
        assert result.status == "uploaded"
        run["results"][sample.name] = result
    names = [s.name for s in run["samples"]]
    begin, confirm = STEP_SECONDS["begin"], STEP_SECONDS["confirm"]
    api = {n: b + c for n, b, c in zip(names, begin, confirm, strict=True)}
    put = dict(zip(names, STEP_SECONDS["put"], strict=True))
    print("api seconds (begin + confirm):", {k: round(v, 3) for k, v in api.items()})
    print("b2 put seconds:", {k: round(v, 3) for k, v in put.items()}, "retries:", B2_RETRIES)
    slow_api = {k: round(v, 2) for k, v in api.items() if v >= API_LIMIT_S}
    # A retried PUT includes the stalled attempt; it is reported above, not timed.
    retried = {r.split(":", 1)[0] for r in B2_RETRIES}
    slow_put = {k: round(v, 2) for k, v in put.items() if v >= PUT_LIMIT_S and k not in retried}
    assert not slow_api, f"API time per upload over {API_LIMIT_S}s: {slow_api}"
    assert not slow_put, f"B2 PUT over {PUT_LIMIT_S}s: {slow_put}"


@needs_all
def test_identical_bytes_are_deduplicated(run: dict[str, Any]) -> None:
    _require_uploads(run)
    sample = run["samples"][0]
    first = run["results"][sample.name]
    copy = _upload(run["service"], f"{run['folder']}/copies/{sample.name}", sample)
    run["results"]["copy"] = copy
    assert copy.outcome == "duplicate" and copy.upload is None
    assert copy.duplicate_of == f"{first.doc_id}@{first.version}"


@needs_all
def test_files_are_listed_and_fuzzy_findable(run: dict[str, Any]) -> None:
    _require_uploads(run)
    scope = Scope(paths=[f"{run['folder']}/*"])
    page = run["catalog"].list_files(scope, "path", 50, None, 20000)
    assert {card.name for card in page.items} == {s.name for s in run["samples"]}

    found = run["catalog"].find_files("FY25 finanse reveiw", "fuzzy", "name", scope, 5, None, 4000)
    assert found.items, "fuzzy search found nothing"
    assert found.items[0].name == "FY25_Finance_Review.pptx"
    assert found.items[0].score is not None and found.items[0].score > 0.2


@needs_all
def test_status_reaches_metadata_extracted(run: dict[str, Any]) -> None:
    _require_uploads(run)
    wake = httpx.post(
        f"{WORKER_BASE_URL}/internal/jobs/wake",
        headers={"Authorization": f"Bearer {INTERNAL_API_TOKEN}"},
        timeout=150,  # the worker may be waking from sleep
    )
    assert wake.status_code == 202, wake.text[:200]

    pending = {name: run["results"][name] for name in (s.name for s in run["samples"])}
    deadline = time.monotonic() + STAGE1_TIMEOUT_S
    details: dict[str, Any] = {}
    while pending and time.monotonic() < deadline:
        for name, result in list(pending.items()):
            detail = run["catalog"].get_file(result.doc_id)
            assert detail is not None
            if detail.file.status != "uploaded":
                details[name] = detail
                del pending[name]
        if pending:
            time.sleep(5)
    assert not pending, f"still not processed after {STAGE1_TIMEOUT_S}s: {sorted(pending)}"

    problems = []
    for sample in run["samples"]:
        detail = details[sample.name]
        latest = detail.versions[0]
        if detail.file.status != "metadata_extracted":
            problems.append((sample.name, detail.file.status, latest.error))
            continue
        if latest.mime_type != sample.mime:
            problems.append((sample.name, "mime", latest.mime_type))
        for key, value in sample.meta.items():
            if latest.file_meta.get(key) != value:
                problems.append((sample.name, key, latest.file_meta.get(key)))
    assert not problems, problems
