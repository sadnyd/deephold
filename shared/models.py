"""Tool contract shared by the API and workers: `Scope`, file cards and paged results.

design.md "Agent tool surface": every search tool takes the same optional `scope`; no scope means
the whole repository. Phase 3 implements the catalog fields of the scope (paths, filename, doc_ids,
types, status). Tags, period, entities and units arrive with the phases that produce them; until
then they are rejected (extra fields are forbidden) rather than silently ignored.

Changing these models changes the agent-facing contract: add fields, do not reshape (AGENTS.md).
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

VersionStatus = Literal[
    "pending_upload",
    "uploaded",
    "metadata_extracted",
    "parsed",
    "tagged",
    "chunked",
    "indexed",
    "failed",
]
# Statuses an agent can filter on (pending uploads are never visible).
VisibleStatus = Literal[
    "uploaded", "metadata_extracted", "parsed", "tagged", "chunked", "indexed", "failed"
]

Glob = Annotated[str, StringConstraints(min_length=1, max_length=300)]
DocId = Annotated[str, StringConstraints(pattern=r"^d_[0-9a-f]{16}$")]
FileType = Annotated[
    str, StringConstraints(min_length=1, max_length=16, pattern=r"^\.?[A-Za-z0-9]+$")
]


class Scope(BaseModel):
    """Pre-filter applied before any ranking. All given fields must match (AND)."""

    model_config = ConfigDict(extra="forbid")

    paths: list[Glob] | None = Field(
        default=None,
        max_length=20,
        description="Path globs, any may match. `*` stays within a folder, `**` crosses folders. "
        "Example: ['/finance/**'].",
    )
    filename: Glob | None = Field(
        default=None, description="Glob on the file name, case-insensitive. Example: '*invoice*'."
    )
    doc_ids: list[DocId] | None = Field(default=None, max_length=200)
    types: list[FileType] | None = Field(
        default=None, max_length=20, description="File extensions, e.g. ['pdf', 'xlsx']."
    )
    status: VisibleStatus | None = Field(
        default=None, description="Only files whose latest version has this status."
    )


class FileCard(BaseModel):
    """One file as tools return it. Later phases add tags, period and summary."""

    doc_id: str
    path: str
    name: str
    type: str
    version: int
    status: VersionStatus
    size_bytes: int
    uploaded_at: datetime
    updated_at: datetime
    deleted: bool = False
    score: float | None = None


class VersionInfo(BaseModel):
    version: int
    status: VersionStatus
    size_bytes: int
    sha256: str
    mime_type: str | None
    uploaded_at: datetime
    failed_stage: str | None = None
    error: str | None = None
    duplicate_of: str | None = None  # "d_…@v" when the bytes were deduplicated (D-027)
    file_meta: dict[str, Any] = Field(default_factory=dict)  # stage 1 output


class FileDetail(BaseModel):
    """`get_file`: the card, file metadata of the latest version and every version."""

    file: FileCard
    versions: list[VersionInfo]


class Page(BaseModel):
    """Paged result. `next_cursor` is opaque; pass it back unchanged to get the next page.

    `truncated` means the per-call token budget ended the page early (fewer than page_size items).
    """

    items: list[FileCard]
    next_cursor: str | None = None
    truncated: bool = False
