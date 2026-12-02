"""File download links (D-042): rules, filename header, the presigned URL, the REST endpoint."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import api.file_tools
import api.main
import api.mcp_server
from shared.downloads import (
    DOWNLOAD_TTL_S,
    DownloadError,
    DownloadLink,
    check_downloadable,
    content_disposition,
    make_link,
)
from tests.unit.helpers import WS
from tests.unit.test_web_app import AUTH, READ, _accept, mcp_settings

DOC = "d_0941c5fc9471f98a"


def _row(**over: Any) -> dict[str, Any]:
    row = {
        "doc_id": DOC,
        "version": 1,
        "path": "/scans/invoice.pdf",
        "name": "invoice.pdf",
        "deleted": False,
        "status": "indexed",
        "failed_stage": None,
        "size_bytes": 169212,
        "sha256": "a" * 64,
        "blob_key": f"dev/raw/default/{DOC}/v1/invoice.pdf",
        "mime_type": "application/pdf",
        "confirmed_at": datetime(2026, 11, 1, tzinfo=UTC),
    }
    return {**row, **over}


def test_rules() -> None:
    assert check_downloadable(_row(), DOC, None).verified
    assert not check_downloadable(_row(status="uploaded"), DOC, None).verified
    assert check_downloadable(_row(status="failed", failed_stage="parse"), DOC, None).verified
    assert (
        check_downloadable(_row(mime_type=None), DOC, None).mime_type == "application/octet-stream"
    )
    # Checked by stage 1 but the upload link may still be live: not verified yet.
    just = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    fresh = _row(confirmed_at=just)
    assert not check_downloadable(fresh, DOC, None, now=just.replace(minute=5)).verified
    assert check_downloadable(fresh, DOC, None, now=just.replace(minute=20)).verified
    assert not check_downloadable(_row(confirmed_at=None), DOC, None).verified
    for row, status in [
        (None, 404),
        (_row(status="pending_upload"), 404),
        (_row(deleted=True), 409),
        (_row(status="failed", failed_stage="metadata"), 409),
    ]:
        with pytest.raises(DownloadError) as err:
            check_downloadable(row, DOC, 2)
        assert err.value.status == status


def test_content_disposition_is_always_an_attachment() -> None:
    header = content_disposition('चालक "नीति".pdf')
    assert header.startswith('attachment; filename="')
    assert '"' not in header.split('filename="')[1].rstrip('"').replace('"; filename*', "")
    assert "filename*=UTF-8''%E0%A4%9A" in header


def test_make_link() -> None:
    calls = []

    def presign(key: str, disposition: str, ctype: str, ttl: int) -> str:
        calls.append((key, disposition, ctype, ttl))
        return "https://b2.example/signed"

    now = datetime(2026, 12, 1, tzinfo=UTC)
    link = make_link(presign, check_downloadable(_row(), DOC, None), now)
    assert link.url == "https://b2.example/signed" and link.expires_in == DOWNLOAD_TTL_S
    assert (link.expires_at - now).total_seconds() == DOWNLOAD_TTL_S
    assert calls == [
        (
            _row()["blob_key"],
            "attachment; filename=\"invoice.pdf\"; filename*=UTF-8''invoice.pdf",
            "application/pdf",
            DOWNLOAD_TTL_S,
        )
    ]


def test_presigned_url_fixes_the_response_headers() -> None:
    """Signing is local: dummy credentials are enough to check the URL."""
    from shared.blobstore import BlobStore
    from shared.config import Settings

    store = BlobStore(
        Settings(
            b2_endpoint="s3.us-east-005.backblazeb2.com",
            b2_bucket="bucket",
            b2_key_id="key-id",
            b2_application_key="not-a-real-key",  # type: ignore[arg-type]
        )
    )
    url = store.presign_get("dev/raw/x/v1/a.html", content_disposition("a.html"), "text/html", 600)
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert parts.path == "/bucket/dev/raw/x/v1/a.html"
    assert query["response-content-disposition"] == [
        "attachment; filename=\"a.html\"; filename*=UTF-8''a.html"
    ]
    assert query["response-content-type"] == ["text/html"]
    assert query["X-Amz-Expires"] == ["600"]


LINK = DownloadLink(
    doc_id=DOC,
    version=1,
    path="/scans/invoice.pdf",
    name="invoice.pdf",
    size_bytes=1,
    mime_type="application/pdf",
    sha256="a" * 64,
    verified=True,
    url="https://b2.example/signed",
    expires_in=600,
    expires_at=datetime(2026, 12, 1, tzinfo=UTC),
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    calls: list[tuple[str, int | None]] = []

    def fake_download(_settings: Any) -> Any:
        def download(workspace: str, doc_id: str, version: int | None) -> DownloadLink:
            assert workspace == WS
            calls.append((doc_id, version))
            if doc_id == "d_00000000000000dd":
                raise DownloadError(409, "deleted")
            return LINK

        return download

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", _accept([READ]))
    monkeypatch.setattr(api.file_tools, "make_download", fake_download)
    test_client = TestClient(api.main.create_app(mcp_settings()))
    test_client.calls = calls  # type: ignore[attr-defined]
    return test_client


def test_rest_download(client: TestClient) -> None:
    with client:
        ok = client.get(f"/v1/files/{DOC}/download?version=1", headers=AUTH)
        assert ok.status_code == 200 and ok.json()["url"] == "https://b2.example/signed"
        assert client.get(f"/v1/files/{DOC}/download").status_code == 401
        assert client.get("/v1/files/d_00000000000000dd/download", headers=AUTH).status_code == 409
        assert client.get("/v1/files/../download", headers=AUTH).status_code == 404
        assert client.get(f"/v1/files/{DOC}/download?version=0", headers=AUTH).status_code == 422
    assert client.calls == [(DOC, 1), ("d_00000000000000dd", None)]  # type: ignore[attr-defined]
