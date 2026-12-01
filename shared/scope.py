"""Scope → SQL pre-filter, name normalisation, cursors and the per-call token budget.

Pure functions (no network) so they are unit-tested directly. Every value reaches SQL as a bound
parameter; only fixed fragments written here are concatenated.
"""

import base64
import json
import re
import unicodedata
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from shared.models import Scope

DEFAULT_TOKEN_BUDGET = 4000
MAX_TOKEN_BUDGET = 20000
MAX_REGEX_LEN = 200


class ScopeError(ValueError):
    """Bad tool input that the caller can fix (shown to the agent as is)."""


def normalize_name(name: str) -> str:
    """Lower-case, Unicode-normalised name with separators folded to single spaces.

    `FY25_Finance-Review.pptx` → `fy25 finance review pptx`. Stored in `documents.name_norm` and
    applied to queries, so fuzzy and exact name matching ignore case and separator style.
    """
    text = unicodedata.normalize("NFKC", name).casefold()
    return re.sub(r"[\s_\-.]+", " ", text).strip()


def file_type(name: str) -> str:
    """Lower-case extension without the dot, or '' when there is none."""
    stem, dot, ext = name.rpartition(".")
    return ext.lower() if dot and stem else ""


def glob_to_regex(glob: str) -> str:
    """Anchored regex (valid in Python and Postgres ARE) for a path or name glob.

    `**` matches across folders, `*` within one folder, `?` one character; everything else is
    literal.
    """
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return "^" + "".join(out) + "$"


def like_escape(text: str) -> str:
    """Escape LIKE wildcards so user text matches literally (default escape char is `\\`)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def check_regex(pattern: str) -> str:
    if not pattern or len(pattern) > MAX_REGEX_LEN:
        raise ScopeError(f"regex must be 1-{MAX_REGEX_LEN} characters")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ScopeError(f"invalid regex: {exc}") from exc
    return pattern


def scope_where(scope: Scope | None, params: dict[str, Any]) -> list[str]:
    """SQL conditions over `d` (documents) and `v` (latest version) for a scope.

    Adds bound values to `params` and returns the fragments to AND together.
    """
    if scope is None:
        return []
    where: list[str] = []
    if scope.paths:
        params["scope_paths"] = [glob_to_regex(p) for p in scope.paths]
        where.append("d.path ~* ANY(%(scope_paths)s)")
    if scope.filename:
        params["scope_filename"] = glob_to_regex(scope.filename)
        where.append("d.name ~* %(scope_filename)s")
    if scope.doc_ids:
        params["scope_doc_ids"] = list(scope.doc_ids)
        where.append("d.doc_id = ANY(%(scope_doc_ids)s)")
    if scope.types:
        params["scope_types"] = sorted({t.lower().lstrip(".") for t in scope.types})
        where.append("lower(substring(d.name from '\\.([^./]+)$')) = ANY(%(scope_types)s)")
    if scope.status:
        params["scope_status"] = scope.status
        where.append("v.status = %(scope_status)s")
    return where


# --- cursors -----------------------------------------------------------------------------------


def encode_cursor(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str, kind: str) -> dict[str, Any]:
    """Decode a cursor made by `encode_cursor` for the same kind of listing.

    Cursors are opaque but not secret: scope and permission filters are always re-applied, so a
    forged cursor can only change where a page starts.
    """
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, TypeError) as exc:
        raise ScopeError("invalid cursor") from exc
    if not isinstance(data, dict) or data.get("t") != kind:
        raise ScopeError("cursor belongs to a different query")
    return data


# --- token budget ------------------------------------------------------------------------------


def estimate_tokens(item: BaseModel) -> int:
    """Rough token count of an item as the agent will receive it (~4 characters per token)."""
    return len(item.model_dump_json()) // 4 + 1


def clamp_budget(token_budget: int | None) -> int:
    if token_budget is None:
        return DEFAULT_TOKEN_BUDGET
    return max(200, min(token_budget, MAX_TOKEN_BUDGET))


def fit_budget[T: BaseModel](items: Sequence[T], budget: int) -> tuple[list[T], bool]:
    """Longest prefix of `items` within `budget` tokens (always at least one item).

    Returns (kept, truncated).
    """
    kept: list[T] = []
    used = 0
    for item in items:
        cost = estimate_tokens(item)
        if kept and used + cost > budget:
            return kept, True
        kept.append(item)
        used += cost
    return kept, False
