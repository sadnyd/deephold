"""Upload flow: path rules, service decisions, REST auth and errors (no network; fakes)."""

import hashlib
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import api.file_tools
import api.main
import api.mcp_server
import api.uploads_api
from api.caller import CallerToken
from api.mcp_server import ALL_SCOPES, READ, WorkOSTokenVerifier
from shared.blobstore import BlobStore, PresignedPut, raw_key
from shared.uploads import (
    BeginUpload,
    PendingVersion,
    Reserved,
    UploadError,
    UploadService,
    validate_path,
)
from tests.unit.helpers import WS
from tests.unit.test_mcp import RESOURCE, _rpc, mcp_settings

SHA = "a" * 64


# --- path and key rules ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/finance/q1.pdf", "/a.txt", "/Reports 2025/März/übersicht.docx", " /x/y.csv "]
)
def test_valid_paths(path: str) -> None:
    assert validate_path(path) == path.strip()


@pytest.mark.parametrize(
    "path",
    [
        "finance/q1.pdf",  # relative
        "/finance/",  # a folder
        "/finance//q1.pdf",
        "/finance/../etc/passwd",
        "/./a.txt",
        "/a\\b.txt",
        "/a\x00b.txt",
        "/" + "x" * 256,
    ],
)
def test_invalid_paths(path: str) -> None:
    with pytest.raises(UploadError) as err:
        validate_path(path)
    assert err.value.status == 400


def test_raw_key_is_sanitised_and_prefixed() -> None:
    key = raw_key("dev", "default", "d_0123456789abcdef", 2, "Q1 report (final)/../x.pdf")
    assert key.startswith("dev/raw/default/d_0123456789abcdef/v2/")
    assert key.split("/v2/")[1] == "Q1_report_final_.._x.pdf"  # no "/" can escape the prefix
    assert raw_key("dev", "w", "d_0", 1, "...").endswith("/v1/file")


def test_presigned_put_is_signed_for_the_key_offline() -> None:
    settings = mcp_settings(
        b2_endpoint="s3.us-east-005.backblazeb2.com",
        b2_bucket="bucket",
        b2_key_id="keyid",
        b2_application_key=SecretStr("not-a-real-key-123"),
    )
    presigned = BlobStore(settings).presign_put("dev/raw/x/v1/a.pdf", "application/pdf", 10)
    parts = urlsplit(presigned.url)
    assert parts.scheme == "https" and parts.path.endswith("/dev/raw/x/v1/a.pdf")
    assert "X-Amz-Signature=" in parts.query and "X-Amz-Expires=900" in parts.query
    assert presigned.headers == {"Content-Type": "application/pdf"}


# --- service -----------------------------------------------------------------------------------


class FakeDB:
    def __init__(self, reserved: Reserved | None = None, version: PendingVersion | None = None):
        self.reserved = reserved or Reserved(
            "d_0123456789abcdef", 1, "pending_upload", "upload_required", "dev/raw/k"
        )
        self.version = version
        self.begin_args: dict[str, Any] = {}
        self.marked: list[tuple[str, int]] = []

    def begin(self, **kwargs: Any) -> Reserved:
        self.begin_args = kwargs
        if self.version is None and self.reserved.blob_key:
            self.version = PendingVersion(
                self.reserved.doc_id,
                self.reserved.version,
                kwargs["path"],
                "pending_upload",
                kwargs["size_bytes"],
                self.reserved.blob_key,
            )
        return self.reserved

    def get_version(self, workspace: str, doc_id: str, version: int) -> PendingVersion | None:
        return self.version

    def mark_uploaded(self, doc_id: str, version: int) -> str:
        self.marked.append((doc_id, version))
        return "uploaded"


class FakeBlobs:
    def __init__(self, stored: int | None = None) -> None:
        self.stored = stored
        self.presigned: list[str] = []
        self.put_calls: list[tuple[str, bytes]] = []

    def presign_put(self, key: str, content_type: str, size: int) -> PresignedPut:
        self.presigned.append(key)
        return PresignedPut("https://b2.test/" + key, {"Content-Type": content_type}, 900)

    def head_size(self, key: str) -> int | None:
        return self.stored

    def put(self, key: str, body: bytes, content_type: str) -> None:
        self.put_calls.append((key, body))
        self.stored = len(body)


def service(db: FakeDB, blobs: FakeBlobs, max_bytes: int = 1000) -> UploadService:
    return UploadService(db, blobs, env="dev", workspace="default", max_bytes=max_bytes)


def test_begin_new_upload_returns_presigned_url() -> None:
    db, blobs = FakeDB(), FakeBlobs()
    result = service(db, blobs).begin(
        BeginUpload(path="/finance/Q1 Report.pdf", size_bytes=10, sha256=SHA.upper()), "user_1"
    )
    assert result.outcome == "upload_required" and result.upload is not None
    assert result.upload.url == "https://b2.test/dev/raw/k"
    assert db.begin_args["sha256"] == SHA  # lower-cased
    assert db.begin_args["mime_type"] == "application/octet-stream"
    assert db.begin_args["key_for"]("d_x", 3) == "dev/raw/default/d_x/v3/Q1_Report.pdf"


@pytest.mark.parametrize("outcome", ["duplicate", "unchanged"])
def test_begin_without_upload_needs_no_url(outcome: Any) -> None:
    db = FakeDB(Reserved("d_0123456789abcdef", 2, "uploaded", outcome, None, "d_x@1"))
    blobs = FakeBlobs()
    result = service(db, blobs).begin(BeginUpload(path="/a.pdf", size_bytes=1, sha256=SHA), "u")
    assert result.upload is None and blobs.presigned == []
    assert result.outcome == outcome


def test_begin_rejects_large_files() -> None:
    with pytest.raises(UploadError) as err:
        service(FakeDB(), FakeBlobs(), max_bytes=5).begin(
            BeginUpload(path="/a.pdf", size_bytes=6, sha256=SHA), "u"
        )
    assert err.value.status == 413


def _pending(status: str = "pending_upload", size: int = 10) -> PendingVersion:
    return PendingVersion("d_0123456789abcdef", 1, "/a.pdf", status, size, "dev/raw/k")


@pytest.mark.parametrize(("stored", "status"), [(None, 409), (9, 409)])
def test_confirm_checks_the_stored_object(stored: int | None, status: int) -> None:
    db = FakeDB(version=_pending())
    with pytest.raises(UploadError) as err:
        service(db, FakeBlobs(stored)).confirm("d_0123456789abcdef", 1)
    assert err.value.status == status and db.marked == []


def test_confirm_marks_uploaded_and_wakes_worker() -> None:
    db, woke = FakeDB(version=_pending()), []
    svc = service(db, FakeBlobs(10))
    svc.wake_worker = lambda: woke.append(1)
    result = svc.confirm("d_0123456789abcdef", 1)
    assert result.status == "uploaded" and db.marked == [("d_0123456789abcdef", 1)]
    assert woke == [1]


def test_confirm_is_idempotent_and_404_for_unknown() -> None:
    db = FakeDB(version=_pending(status="metadata_extracted"))
    result = service(db, FakeBlobs(None)).confirm("d_0123456789abcdef", 1)
    assert result.status == "metadata_extracted" and db.marked == []
    with pytest.raises(UploadError) as err:
        service(FakeDB(), FakeBlobs()).confirm("d_0123456789abcdef", 1)
    assert err.value.status == 404


def test_upload_bytes_hashes_stores_and_confirms() -> None:
    db, blobs = FakeDB(), FakeBlobs()
    result = service(db, blobs).upload_bytes("/notes/a.txt", b"hello", "text/plain", "u")
    assert db.begin_args["sha256"] == hashlib.sha256(b"hello").hexdigest()
    assert blobs.put_calls == [("dev/raw/k", b"hello")]
    assert result.outcome == "confirmed" and result.status == "uploaded"


# --- REST --------------------------------------------------------------------------------------


def _accept_with(scopes: list[str]) -> Callable[..., Any]:
    async def accept(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        if token != "good":
            return None
        return CallerToken(
            token=token,
            client_id="c",
            scopes=scopes,
            expires_at=int(time.time()) + 300,
            resource=RESOURCE,
            subject="user_123",
            workspace=WS,
            role="writer",
            access="active",
        )

    return accept


@pytest.fixture
def rest(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str], UploadService | None], Any]:
    def make(scopes: list[str], svc: UploadService | None) -> TestClient:
        monkeypatch.setattr(
            api.mcp_server.WorkOSTokenVerifier, "verify_token", _accept_with(scopes)
        )
        if svc is not None:
            monkeypatch.setattr(api.uploads_api, "make_upload_service", lambda _s, _ws: svc)
        return TestClient(api.main.create_app(mcp_settings()))

    return make


BODY = {"path": "/finance/q1.pdf", "size_bytes": 10, "sha256": SHA, "mime_type": "application/pdf"}


def test_rest_requires_bearer_and_write_scope(rest: Any) -> None:
    client = rest([READ], service(FakeDB(), FakeBlobs()))
    no_token = client.post("/v1/uploads", json=BODY)
    assert (
        no_token.status_code == 401 and "resource_metadata" in no_token.headers["www-authenticate"]
    )
    bad = client.post("/v1/uploads", json=BODY, headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    reader = client.post("/v1/uploads", json=BODY, headers={"Authorization": "Bearer good"})
    assert reader.status_code == 403


def test_rest_begin_and_confirm(rest: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    woke: list[int] = []
    monkeypatch.setattr(api.uploads_api, "wake_worker", lambda _s: woke.append(1))
    db, blobs = FakeDB(), FakeBlobs()
    client = rest(list(ALL_SCOPES), service(db, blobs))
    auth = {"Authorization": "Bearer good"}
    begun = client.post("/v1/uploads", json=BODY, headers=auth)
    assert begun.status_code == 201, begun.text
    assert begun.json()["upload"]["url"].startswith("https://b2.test/")
    assert db.begin_args["actor"] == "user_123"

    not_yet = client.post("/v1/uploads/d_0123456789abcdef/1/confirm", headers=auth)
    assert not_yet.status_code == 409 and woke == []
    blobs.stored = 10
    done = client.post("/v1/uploads/d_0123456789abcdef/1/confirm", headers=auth)
    assert done.status_code == 200 and done.json()["status"] == "uploaded"
    assert woke == [1]


def test_rest_validation_and_unconfigured(rest: Any) -> None:
    client = rest(list(ALL_SCOPES), None)  # real factory; settings have no DATABASE_URL
    auth = {"Authorization": "Bearer good"}
    bad_sha = client.post("/v1/uploads", json={**BODY, "sha256": "xyz"}, headers=auth)
    assert bad_sha.status_code == 422
    bad_id = client.post("/v1/uploads/../1/confirm", headers=auth)
    assert bad_id.status_code in {404, 422}
    unconfigured = client.post("/v1/uploads", json=BODY, headers=auth)
    assert unconfigured.status_code == 503
    assert unconfigured.json() == {"error": "uploads are not configured on this server"}


# --- MCP upload_file ---------------------------------------------------------------------------


def _mcp_upload(
    monkeypatch: pytest.MonkeyPatch, scopes: list[str], args: dict[str, Any], svc: UploadService
) -> tuple[dict[str, Any], list[int]]:
    woke: list[int] = []
    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", _accept_with(scopes))
    monkeypatch.setattr(api.file_tools, "make_upload_service", lambda _s, _ws: svc)
    monkeypatch.setattr(api.file_tools, "wake_worker", lambda _s: woke.append(1))
    with TestClient(api.main.create_app(mcp_settings(mcp_upload_max_bytes=16))) as client:
        _rpc(
            client,
            "good",
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
            1,
        )
        result: dict[str, Any] = _rpc(
            client, "good", "tools/call", {"name": "upload_file", "arguments": args}, 2
        )
    return result, woke


def test_upload_file_stores_and_confirms(monkeypatch: pytest.MonkeyPatch) -> None:
    db, blobs = FakeDB(), FakeBlobs()
    args = {"path": "/notes/a.txt", "content_base64": "aGVs\nbG8=", "mime_type": "text/plain"}
    result, woke = _mcp_upload(monkeypatch, list(ALL_SCOPES), args, service(db, blobs))
    assert not result.get("isError"), result
    assert result["structuredContent"]["status"] == "uploaded"
    assert blobs.put_calls == [("dev/raw/k", b"hello")]
    assert db.begin_args["actor"] == "user_123"
    for _ in range(50):  # the wake runs on a background thread
        if woke:
            break
        time.sleep(0.01)
    assert woke == [1]


@pytest.mark.parametrize(
    ("scopes", "args", "message"),
    [
        ([READ], {"path": "/a.txt", "content_base64": "aGk="}, ""),
        (list(ALL_SCOPES), {"path": "/a.txt", "content_base64": "not base64!"}, "base64"),
        (list(ALL_SCOPES), {"path": "/a.txt", "content_base64": "QUFB" * 10}, "byte limit"),
        (list(ALL_SCOPES), {"path": "relative.txt", "content_base64": "aGk="}, "must start"),
    ],
)
def test_upload_file_refusals(
    monkeypatch: pytest.MonkeyPatch, scopes: list[str], args: dict[str, Any], message: str
) -> None:
    blobs = FakeBlobs()
    result, woke = _mcp_upload(monkeypatch, scopes, args, service(FakeDB(), blobs))
    assert result.get("isError")
    assert message in result["content"][0]["text"]
    assert blobs.put_calls == [] and woke == []
