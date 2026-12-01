"""Scope contract, glob/regex handling, cursors and token budget (no network)."""

import re
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from shared.models import FileCard, Scope
from shared.scope import (
    ScopeError,
    check_regex,
    decode_cursor,
    encode_cursor,
    file_type,
    fit_budget,
    glob_to_regex,
    like_escape,
    normalize_name,
    scope_where,
)


@pytest.mark.parametrize(
    ("name", "norm"),
    [
        ("FY25_Finance-Review.pptx", "fy25 finance review pptx"),
        ("  Q1   report..PDF ", "q1 report pdf"),
        ("Stra\u00dfe \uff21.txt", "strasse a txt"),  # sharp s, full-width A
    ],
)
def test_normalize_name(name: str, norm: str) -> None:
    assert normalize_name(name) == norm


@pytest.mark.parametrize(
    ("name", "ext"), [("a.PDF", "pdf"), ("archive.tar.gz", "gz"), ("README", ""), (".env", "")]
)
def test_file_type(name: str, ext: str) -> None:
    assert file_type(name) == ext


@pytest.mark.parametrize(
    ("glob", "path", "hit"),
    [
        ("/finance/**", "/finance/2025/q1.pdf", True),
        ("/finance/*", "/finance/2025/q1.pdf", False),
        ("/finance/*", "/finance/q1.pdf", True),
        ("*invoice*", "March invoice (1).pdf", True),
        ("q?.pdf", "q1.pdf", True),
        ("q?.pdf", "q10.pdf", False),
        ("a+b.txt", "aab.txt", False),  # + is literal
        ("a+b.txt", "a+b.txt", True),
    ],
)
def test_glob_to_regex(glob: str, path: str, hit: bool) -> None:
    assert bool(re.match(glob_to_regex(glob), path, re.IGNORECASE)) is hit


def test_like_escape() -> None:
    assert like_escape("50%_off\\") == "50\\%\\_off\\\\"


def test_check_regex_rejects_bad_and_long_patterns() -> None:
    assert check_regex("^inv.*2025") == "^inv.*2025"
    with pytest.raises(ScopeError):
        check_regex("(unclosed")
    with pytest.raises(ScopeError):
        check_regex("a" * 201)


def test_scope_rejects_unknown_fields_and_bad_ids() -> None:
    with pytest.raises(ValidationError):
        Scope.model_validate({"tags": {"all": ["finance"]}})  # arrives in Phase 6
    with pytest.raises(ValidationError):
        Scope.model_validate({"doc_ids": ["d_1; drop table documents"]})
    with pytest.raises(ValidationError):
        Scope.model_validate({"status": "pending_upload"})


def test_scope_where_binds_every_value() -> None:
    params: dict[str, object] = {}
    scope = Scope(
        paths=["/finance/**"],
        filename="*invoice*",
        doc_ids=["d_0123456789abcdef"],
        types=[".PDF", "xlsx"],
        status="indexed",
    )
    where = scope_where(scope, params)
    assert len(where) == 5
    assert params["scope_types"] == ["pdf", "xlsx"]
    assert params["scope_paths"] == [glob_to_regex("/finance/**")]
    joined = " ".join(where)
    assert "finance" not in joined and "invoice" not in joined  # values are never inlined


def test_scope_where_empty() -> None:
    params: dict[str, object] = {}
    assert scope_where(None, params) == [] and params == {}
    assert scope_where(Scope(), params) == []


def test_cursor_round_trip_and_kind_check() -> None:
    cursor = encode_cursor({"t": "list:path", "k": "/a", "id": "d_0123456789abcdef"})
    assert decode_cursor(cursor, "list:path")["k"] == "/a"
    with pytest.raises(ScopeError):
        decode_cursor(cursor, "list:updated")
    with pytest.raises(ScopeError):
        decode_cursor("not*base64!", "list:path")


def _card(i: int, path_len: int = 10) -> FileCard:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    return FileCard(
        doc_id=f"d_{i:016x}",
        path="/" + "x" * path_len,
        name="x",
        type="",
        version=1,
        status="uploaded",
        size_bytes=1,
        uploaded_at=now,
        updated_at=now,
    )


def test_fit_budget_cuts_but_keeps_at_least_one() -> None:
    cards = [_card(i) for i in range(10)]
    kept, truncated = fit_budget(cards, 10_000)
    assert len(kept) == 10 and not truncated
    kept, truncated = fit_budget(cards, 200)
    assert 1 <= len(kept) < 10 and truncated
    kept, truncated = fit_budget([_card(0, 5000)], 200)
    assert len(kept) == 1 and not truncated
