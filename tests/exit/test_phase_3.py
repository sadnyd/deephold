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
from shared.catalog import DEFAULT_WORKSPACE, Catalog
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
PUT_TIMEOUT_S = 15.0  # a PUT stalled this long is retried
PUT_ATTEMPTS = 3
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
        "catalog": Catalog(database_url, DEFAULT_WORKSPACE),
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
    """PUT to a presigned URL with up to 3 attempts on a stall, a dropped connection or a B2
    500/503 (Backblaze asks clients to retry those), as the upload page does. Safe: the key is
    fixed, so a repeat overwrites the same bytes."""
    for attempt in range(1, PUT_ATTEMPTS + 1):
        try:
            response = B2_HTTP.put(url, content=data, headers=headers, timeout=PUT_TIMEOUT_S)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if attempt == PUT_ATTEMPTS:
                raise
            B2_RETRIES.append(f"{name}: {type(exc).__name__}")
        else:
            if response.status_code not in (500, 503) or attempt == PUT_ATTEMPTS:
                return response
            B2_RETRIES.append(f"{name}: HTTP {response.status_code}")
        time.sleep(attempt)
    raise AssertionError("unreachable")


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
    """D-032: the API's own time per upload (begin + confirm) is under 1 s. The client's PUT of
    the bytes straight to B2 is B2's latency: reported, not gated (it must still succeed, with one
    retry on a stall)."""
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
    assert not slow_api, f"API time per upload over {API_LIMIT_S}s: {slow_api}"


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


STAGE1_DONE = {"metadata_extracted", "parsed", "tagged", "chunked", "indexed"}  # D-037, D-041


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
        # From Phase 4 a file moves on to stage 2 (`parsed`), and stub files that no parser can
        # read fail there (`failed_stage = parse`). Either way stage 1 has done its job.
        stage1_done = detail.file.status in STAGE1_DONE or (
            detail.file.status == "failed" and latest.failed_stage in {"parse", "chunk", "index"}
        )
        if not stage1_done:
            problems.append((sample.name, detail.file.status, latest.error))
            continue
        if latest.mime_type != sample.mime:
            problems.append((sample.name, "mime", latest.mime_type))
        for key, value in sample.meta.items():
            if latest.file_meta.get(key) != value:
                problems.append((sample.name, key, latest.file_meta.get(key)))
    assert not problems, problems


@needs_all
def test_identical_bytes_are_deduplicated(run: dict[str, Any]) -> None:
    """Runs after stage 1: only hash-checked bytes are reused (Phase 3 review #4)."""
    _require_uploads(run)
    sample = run["samples"][0]
    first = run["results"][sample.name]
    copy = _upload(run["service"], f"{run['folder']}/copies/{sample.name}", sample)
    run["results"]["copy"] = copy
    assert copy.outcome == "duplicate" and copy.upload is None
    assert copy.duplicate_of == f"{first.doc_id}@{first.version}"
    assert copy.status in STAGE1_DONE  # the copy shares the checked source's state
