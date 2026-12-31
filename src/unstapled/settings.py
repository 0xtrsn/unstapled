# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the user chose for a scan. Lengths are millimeters."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

MM_PER_INCH = 25.4
WIDTH_RANGE = (2 * MM_PER_INCH, 8.7 * MM_PER_INCH)
LENGTH_RANGE = (2 * MM_PER_INCH, 34 * MM_PER_INCH)
LONGEST_SHEETS = (355, 460, 860)
RESOLUTIONS = (150, 300, 600)
ROTATIONS = (0, 90, 180, 270)


class Color(StrEnum):
    COLOR = "color"
    GRAY = "gray"
    BLACK_AND_WHITE = "bw"


class Sides(StrEnum):
    BOTH = "both"
    ONE = "one"


class Loading(StrEnum):
    FACE_UP = "face_up"
    FACE_DOWN = "face_down"


class SaveAs(StrEnum):
    PDF = "pdf"
    PNG = "png"
    JPG = "jpg"


class NewDocument(StrEnum):
    """What starts a new document."""

    STACK = "stack"
    LOAD = "load"
    SHEET = "sheet"


class PageSize(StrEnum):
    EXACT = "exact"
    AUTO_LENGTH = "auto_length"  # the scanner senses where the paper ends
    AUTO_CROP = "auto_crop"  # the driver looks for edges, and trims white paper short


class PdfQuality(StrEnum):
    SMALLER = "smaller"  # JPG pages
    LOSSLESS = "lossless"


class Side(StrEnum):
    """A side of a sheet as a reader sees it, not which sensor scanned it."""

    FRONT = "front"
    BACK = "back"


@dataclass(frozen=True)
class ExactSize:
    """Sheet size as fed: width across the feeder, then length."""

    width: float
    length: float

    def __post_init__(self) -> None:
        for name, value, (low, high) in (
            ("width", self.width, WIDTH_RANGE),
            ("length", self.length, LENGTH_RANGE),
        ):
            # Written this way round so that NaN is refused too.
            if not low - 1e-6 <= value <= high + 1e-6:
                raise ValueError(
                    f"Page {name} must be {low / MM_PER_INCH:g} to {high / MM_PER_INCH:g} inches."
                )


LETTER = ExactSize(8.5 * MM_PER_INCH, 11 * MM_PER_INCH)


@dataclass(frozen=True)
class ScanSettings:
    """One set of choices. Frozen, so a worker thread can't see it change mid-load."""

    color: Color = Color.COLOR
    sides: Sides = Sides.BOTH
    page_size: PageSize = PageSize.EXACT
    exact_size: ExactSize = LETTER  # used by EXACT only
    longest_sheet: int = 355  # used by the automatic sizes only
    resolution: int = 300
    loading: Loading = Loading.FACE_UP
    rotate: int = 0  # degrees clockwise
    turn_backs_opposite: bool = True
    save_as: SaveAs = SaveAs.PDF
    new_document: NewDocument = NewDocument.STACK
    keep_raw: bool = False
    pdf_quality: PdfQuality | None = None  # None means decide from keep_raw

    def __post_init__(self) -> None:
        for name, value, allowed in (
            ("Longest sheet", self.longest_sheet, LONGEST_SHEETS),
            ("Resolution", self.resolution, RESOLUTIONS),
            ("Rotate", self.rotate, ROTATIONS),
        ):
            if value not in allowed:
                raise ValueError(f"{name} must be one of {', '.join(map(str, allowed))}.")
        if self.color is Color.BLACK_AND_WHITE and self.save_as is SaveAs.JPG:
            raise ValueError("JPG can't store black and white pages. Save as PNG or PDF.")

    def side_at(self, arrival: int) -> Side:
        """Which side the scanner sends at this position in a load, counting from 0.

        The underside of each sheet comes first. Face up, the underside is the back.
        """
        if self.sides is Sides.ONE:
            return Side.FRONT
        underside_first = arrival % 2 == 0
        face_up = self.loading is Loading.FACE_UP
        return Side.BACK if underside_first == face_up else Side.FRONT

    def rotation_for(self, side: Side) -> int:
        """Degrees clockwise needed to turn this side upright."""
        if side is Side.BACK and self.turn_backs_opposite:
            return (360 - self.rotate) % 360
        return self.rotate

    @property
    def smaller_pdf(self) -> bool:
        """Whether PDF pages are stored as JPG. Black and white always stays 1 bit."""
        if self.color is Color.BLACK_AND_WHITE:
            return False
        if self.pdf_quality is None:
            return not self.keep_raw
        return self.pdf_quality is PdfQuality.SMALLER

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScanSettings:
        """Rebuild from `to_dict` output. Anything missing gets its default."""
        values = dict(data)
        for name, kind in (
            ("color", Color),
            ("sides", Sides),
            ("page_size", PageSize),
            ("loading", Loading),
            ("save_as", SaveAs),
            ("new_document", NewDocument),
        ):
            if name in values:
                values[name] = kind(values[name])
        if values.get("pdf_quality") is not None:
            values["pdf_quality"] = PdfQuality(values["pdf_quality"])
        if "exact_size" in values and values["exact_size"] is None:
            # Written before page_size existed, when no size meant auto-crop.
            del values["exact_size"]
            values.setdefault("page_size", PageSize.AUTO_CROP)
        if "exact_size" in values:
            values["exact_size"] = ExactSize(**values["exact_size"])
        return cls(**values)
