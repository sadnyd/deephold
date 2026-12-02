"""Locator: the stable address of a unit, a block, or a span in a block (D-036).

String form `d_…@{version}[/{unit}[/b:{n}[-{m}][#{start}-{end}]]]`, e.g.
`d_3576d78c171b5639@1/slide:7/b:3#0-120`. `b:{n}-{m}` is a run of blocks in one unit (a search
hit's whole chunk, D-044); a character range needs a single block. `path` and `section` are
display labels and are ignored when a locator is parsed or compared.
"""

import re
from typing import Self

from pydantic import BaseModel, Field, model_validator

UNIT_KINDS = ("page", "slide", "sheet", "section")
_UNIT = r"(?:page|slide|sheet):[1-9]\d{0,5}|section:(?:0|[1-9]\d{0,5})"
_PATTERN = re.compile(
    rf"^(?P<doc>d_[0-9a-f]{{16}})@(?P<ver>[1-9]\d{{0,6}})"
    rf"(?:/(?P<unit>{_UNIT})(?:/b:(?P<block>[1-9]\d{{0,6}})(?:-(?P<last>[1-9]\d{{0,6}}))?"
    rf"(?:#(?P<start>\d{{1,9}})-(?P<end>\d{{1,9}}))?)?)?$"
)
UNIT_PATTERN = re.compile(rf"^(?:{_UNIT})$")


class LocatorError(ValueError):
    pass


class Locator(BaseModel):
    doc_id: str = Field(pattern=r"^d_[0-9a-f]{16}$")
    version: int = Field(ge=1)
    unit: str | None = Field(default=None, pattern=UNIT_PATTERN.pattern)
    block: str | None = Field(default=None, pattern=r"^b:[1-9]\d{0,6}(?:-[1-9]\d{0,6})?$")
    char_range: tuple[int, int] | None = None
    path: str | None = None  # label only
    section: str | None = None  # label only

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.block is not None and self.unit is None:
            raise ValueError("a block needs a unit")
        if self.block is not None and "-" in self.block:
            first, last = (int(n) for n in self.block[2:].split("-"))
            if last <= first:
                raise ValueError("a block range b:n-m needs m > n")
            if self.char_range is not None:
                raise ValueError("char_range needs a single block, not a range")
        if self.char_range is not None:
            if self.block is None:
                raise ValueError("char_range needs a block")
            start, end = self.char_range
            if not 0 <= start < end:
                raise ValueError("char_range must be [start, end) with 0 <= start < end")
        return self

    @property
    def block_no(self) -> int | None:
        """The first (or only) block."""
        return int(self.block[2:].split("-")[0]) if self.block else None

    @property
    def block_last(self) -> int | None:
        """The last block of a range, or the only block."""
        return int(self.block[2:].split("-")[-1]) if self.block else None

    def to_string(self) -> str:
        out = f"{self.doc_id}@{self.version}"
        if self.unit:
            out += f"/{self.unit}"
            if self.block:
                out += f"/{self.block}"
                if self.char_range:
                    out += f"#{self.char_range[0]}-{self.char_range[1]}"
        return out

    @classmethod
    def parse(cls, value: "str | dict[str, object] | Locator") -> "Locator":
        if isinstance(value, Locator):
            return value
        if isinstance(value, dict):
            try:
                return cls.model_validate(value)
            except ValueError as exc:
                raise LocatorError(f"invalid locator: {exc}") from exc
        match = _PATTERN.match(value.strip())
        if match is None:
            raise LocatorError(
                "invalid locator; expected "
                "d_<16 hex>@<version>[/<unit>[/b:<n>[-<m>][#<start>-<end>]]]"
                ", e.g. d_3576d78c171b5639@1/slide:7/b:3 or …/page:2/b:4-6"
            )
        start, end = match["start"], match["end"]
        try:
            return cls(
                doc_id=match["doc"],
                version=int(match["ver"]),
                unit=match["unit"],
                block=(
                    None
                    if not match["block"]
                    else f"b:{match['block']}-{match['last']}"
                    if match["last"]
                    else f"b:{match['block']}"
                ),
                char_range=(int(start), int(end)) if start is not None and end else None,
            )
        except ValueError as exc:
            raise LocatorError(f"invalid locator: {exc}") from exc
