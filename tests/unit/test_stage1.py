"""Stage 1: type sniffing and file metadata on generated samples; job runner (no network)."""

import hashlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from shared.config import Settings
from tests.samples import DE, EN, ENCRYPTED_PACKAGE, mixed_set
from tests.samples import blank_pdf as _blank_pdf
from tests.samples import docx as _docx
from tests.samples import pptx as _pptx
from tests.samples import text_pdf as _text_pdf
from tests.samples import xlsx as _xlsx
from tests.samples import zip_parts as _zip
from workers.app import create_app
from workers.jobs import Job, PermanentError, Runner, VersionToProcess, run_metadata_stage
from workers.stage1 import detect_language, extract, sniff


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


# --- extraction --------------------------------------------------------------------------------


def test_text_pdf(tmp_path: Path) -> None:
    mime, meta = extract(_write(tmp_path, "x.bin", _text_pdf(EN)), "x.bin")
    assert mime == "application/pdf"  # from content, not the extension
    assert meta["page_count"] == 1 and meta["title"] == "FY25 Finance Review"
    assert meta["author"] == "Finance Team"
    assert meta["needs_ocr"] is False and meta["encrypted"] is False
    assert meta["language"] == "en"


def test_scanned_pdf_needs_ocr(tmp_path: Path) -> None:
    _, meta = extract(_write(tmp_path, "scan.pdf", _blank_pdf(3)), "scan.pdf")
    assert meta["page_count"] == 3 and meta["needs_ocr"] is True
    assert meta["title"] == "Scanned contract" and "language" not in meta


def test_encrypted_pdf_is_flagged(tmp_path: Path) -> None:
    _, meta = extract(_write(tmp_path, "locked.pdf", _blank_pdf(2, "pw")), "locked.pdf")
    assert meta["encrypted"] is True
    assert "page_count" not in meta  # cannot open without the password


def test_docx(tmp_path: Path) -> None:
    mime, meta = extract(_write(tmp_path, "memo.docx", _docx(DE)), "memo.docx")
    assert mime.endswith("wordprocessingml.document")
    assert meta["page_count"] == 3 and meta["title"] == "Board Deck"
    assert meta["author"] == "Asha" and meta["created"] == "2025-04-01T10:00:00Z"
    assert meta["language"] == "de"


def test_pptx_counts_slides(tmp_path: Path) -> None:
    _, meta = extract(_write(tmp_path, "deck.pptx", _pptx(12)), "deck.pptx")
    assert meta["kind"] == "pptx" and meta["slide_count"] == 12 and meta["language"] == "en"


def test_xlsx_sheets(tmp_path: Path) -> None:
    _, meta = extract(_write(tmp_path, "book.xlsx", _xlsx()), "book.xlsx")
    assert meta["sheet_count"] == 2 and meta["sheet_names"] == ["Opex", "Capex"]


def test_encrypted_office_file(tmp_path: Path) -> None:
    data = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 500 + ENCRYPTED_PACKAGE + b"\x00" * 10
    mime, meta = extract(_write(tmp_path, "secret.docx", data), "secret.docx")
    assert meta["kind"] == "ole" and meta["encrypted"] is True
    assert mime == "application/x-ole-storage"


@pytest.mark.parametrize(
    ("name", "data", "kind", "mime"),
    [
        ("a.csv", b"region,amount\nIN,10\n", "text", "text/csv"),
        ("a.md", "# Überblick\n".encode(), "text", "text/markdown"),
        ("a.txt", b"", "text", "text/plain"),
        ("a.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 20, "image", "image/png"),
        ("a.zip", _zip({"x.txt": "x"}), "zip", "application/zip"),
        ("a.pdf", b"\x00\x01\x02binary", "unknown", "application/octet-stream"),
    ],
)
def test_sniff(tmp_path: Path, name: str, data: bytes, kind: str, mime: str) -> None:
    assert sniff(_write(tmp_path, name, data), name) == (kind, mime)


def test_text_file_lines_and_language(tmp_path: Path) -> None:
    _, meta = extract(_write(tmp_path, "n.txt", ((EN + "\n") * 3).encode()), "n.txt")
    assert meta["line_count"] == 3 and meta["language"] == "en"


def test_image_needs_ocr(tmp_path: Path) -> None:
    _, meta = extract(_write(tmp_path, "s.jpg", b"\xff\xd8\xff" + b"\x00" * 10), "s.jpg")
    assert meta["needs_ocr"] is True


def test_short_text_has_no_language() -> None:
    assert detect_language("Q1 2025") is None


def test_corrupt_docx_is_unreadable(tmp_path: Path) -> None:
    bad = _zip({"word/document.xml": "<not-closed"})
    with pytest.raises(Exception, match="docx could not be read"):
        extract(_write(tmp_path, "bad.docx", bad), "bad.docx")


# --- runner ------------------------------------------------------------------------------------

JOB = Job(
    job_id=1, doc_id="d_0123456789abcdef", version=1, stage="metadata", attempts=1, max_attempts=3
)


def _version(data: bytes, **overrides: Any) -> VersionToProcess:
    values: dict[str, Any] = {
        "doc_id": JOB.doc_id,
        "version": 1,
        "name": "notes.txt",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
        "blob_key": "dev/raw/k",
        "status": "uploaded",
    }
    values.update(overrides)
    return VersionToProcess(**values)


def _download(data: bytes) -> Any:
    def download(key: str, dest: Path) -> None:
        dest.write_bytes(data)

    return download


def test_stage_checks_hash_and_size() -> None:
    data = EN.encode()
    mime, meta = run_metadata_stage(_version(data), _download(data))
    assert mime == "text/plain" and meta["language"] == "en"
    with pytest.raises(PermanentError, match="SHA-256"):
        run_metadata_stage(_version(data, sha256="0" * 64), _download(data))
    with pytest.raises(PermanentError, match="size"):
        run_metadata_stage(_version(data), _download(data + b"!"))


class FakeQueue:
    def __init__(self, version: VersionToProcess | None, jobs: int = 1) -> None:
        self._version, self._jobs = version, jobs
        self.finished: list[tuple[str, dict[str, Any]]] = []
        self.failures: list[tuple[str, bool]] = []

    def claim(self) -> Job | None:
        if self._jobs == 0:
            return None
        self._jobs -= 1
        return JOB

    def version(self, job: Job) -> VersionToProcess | None:
        return self._version

    def finish_metadata(self, job: Job, mime: str, meta: dict[str, Any]) -> None:
        self.finished.append((mime, meta))

    def retry_or_fail(self, job: Job, error: str, permanent: bool) -> bool:
        self.failures.append((error, permanent))
        return permanent


def test_runner_finishes_a_good_job() -> None:
    data = EN.encode()
    queue = FakeQueue(_version(data), jobs=2)
    assert Runner(queue, _download(data), list).run() == 2  # type: ignore[arg-type]
    assert len(queue.finished) == 2 and queue.failures == []


def test_runner_fails_bad_bytes_permanently() -> None:
    queue = FakeQueue(_version(b"x", sha256="0" * 64))
    Runner(queue, _download(b"x"), list).run()  # type: ignore[arg-type]
    assert queue.failures == [("stored bytes do not match the SHA-256 given at upload", True)]


def test_runner_retries_transient_errors_and_scrubs_secrets() -> None:
    def broken(key: str, dest: Path) -> None:
        raise ConnectionError("B2 said no to key supersecretvalue")

    queue = FakeQueue(_version(b"x"))
    Runner(queue, broken, lambda: ["supersecretvalue"]).run()  # type: ignore[arg-type]
    ((error, permanent),) = queue.failures
    assert not permanent and "supersecretvalue" not in error and "ConnectionError" in error


# --- wake endpoint -----------------------------------------------------------------------------


class FakeRunner:
    def __init__(self) -> None:
        self.woken = 0

    def wake(self) -> bool:
        self.woken += 1
        return True


def _worker(runner: Any = None, **overrides: Any) -> TestClient:
    settings = Settings(
        app_env="dev", internal_api_token=SecretStr("test-token-123456"), **overrides
    )
    return TestClient(create_app(settings, runner=runner))


def test_wake_needs_internal_token() -> None:
    runner = FakeRunner()
    client = _worker(runner)
    assert client.post("/internal/jobs/wake").status_code == 401
    ok = client.post("/internal/jobs/wake", headers={"Authorization": "Bearer test-token-123456"})
    assert ok.status_code == 202 and ok.json() == {"started": True} and runner.woken == 1


def test_wake_without_configuration_is_503() -> None:
    client = _worker(None)
    response = client.post(
        "/internal/jobs/wake", headers={"Authorization": "Bearer test-token-123456"}
    )
    assert response.status_code == 503


def test_runner_starts_on_boot() -> None:
    runner = FakeRunner()
    with _worker(runner):
        pass
    assert runner.woken == 1


def test_mixed_set_matches_stage1(tmp_path: Path) -> None:
    """The exit-test samples produce the stage 1 results the exit test expects."""
    samples = mixed_set("unit-run")
    assert len(samples) == 20 and len({s.name for s in samples}) == 20
    for sample in samples:
        mime, meta = extract(_write(tmp_path, sample.name, sample.data), sample.name)
        assert mime == sample.mime, sample.name
        for key, value in sample.meta.items():
            assert meta.get(key) == value, (sample.name, key, meta.get(key))
