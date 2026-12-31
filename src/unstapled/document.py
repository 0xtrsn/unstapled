# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""A document being scanned: its raw images, and document.json describing them.

Raw images are numbered in the order they arrived, and their pixels never change.
They arrive as TIFF and are repacked as PNG; see convert.py.
Reading order is the order of `pages`, so putting pages right costs one small
file write instead of renaming images, and a crash can't leave it half done.

Nothing here assumes a raw image is used by only one page. The booklet splitter
will need two pages from one image, each with its own crop.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from unstapled.settings import ROTATIONS, Loading, ScanSettings, Side, Sides

FORMAT_VERSION = 1
FILE_NAME = "document.json"
_IMAGE = re.compile(r"(\d+)\.(?:png|tiff)")  # those still being written end in .part

# These say how to save, not how to scan, so they can change after the first page.
OPEN_SETTINGS = ("rotate", "turn_backs_opposite", "save_as", "keep_raw", "pdf_quality")


class DocumentError(Exception):
    """document.json can't be used. The message is written for the user."""


@dataclass(frozen=True)
class ScannedSide:
    """One image as it came from the scanner."""

    file: str
    sheet: int  # position in the load, counting from 1 at the bottom of the stack
    side: Side

    @classmethod
    def arriving(cls, file: str, arrival: int, settings: ScanSettings) -> ScannedSide:
        """Describe an image from its position in the load, counting from 0."""
        per_sheet = 2 if settings.sides is Sides.BOTH else 1
        return cls(file, arrival // per_sheet + 1, settings.side_at(arrival))


@dataclass(frozen=True)
class Page:
    file: str
    load: int
    sheet: int
    side: Side
    rotation: int  # degrees clockwise, applied when saving
    keep: bool | None = None  # the user's answer if it looked blank; None if not asked

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Page:
        page = cls(**{**data, "side": Side(data["side"])})
        # A name with a folder in it could point outside the document.
        if Path(page.file).name != page.file or page.file in ("", ".", ".."):
            raise ValueError(f"bad image name {page.file!r}")
        if page.rotation not in ROTATIONS:
            raise ValueError(f"bad rotation {page.rotation!r}")
        if page.keep not in (True, False, None):
            raise ValueError(f"bad keep {page.keep!r}")
        return page


def raw_images(directory: Path) -> list[tuple[int, str]]:
    """Finished images and their numbers, in the order they were scanned.

    A crash can leave an image as both PNG and TIFF. They match, so either will do.
    """
    names = (path.name for path in directory.iterdir())
    return sorted({int(m[1]): m[0] for name in names if (m := _IMAGE.fullmatch(name))}.items())


class Document:
    def __init__(self, directory: Path, settings: ScanSettings, pages: list[Page]) -> None:
        self.directory = directory
        self.settings = settings
        self.pages = pages
        # Pages are added by the scanning thread while others repack earlier ones.
        self._lock = threading.RLock()

    @classmethod
    def create(cls, directory: Path, settings: ScanSettings) -> Document:
        """Start a document in a new or empty folder."""
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.iterdir()):
            raise DocumentError(f"{directory} already has files in it. Choose a new folder.")
        document = cls(directory, settings, [])
        document.save()
        return document

    @classmethod
    def open(cls, directory: Path) -> Document:
        path = directory / FILE_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            version = data["version"]
            if version != FORMAT_VERSION:
                raise DocumentError(
                    f"{path} uses format {version}, and this version of Unstapled "
                    f"reads format {FORMAT_VERSION}."
                )
            settings = ScanSettings.from_dict(data["settings"])
            pages = [Page.from_dict(page) for page in data["pages"]]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise DocumentError(f"Couldn't read {path}: {error}") from error
        return cls(directory, settings, pages)

    def save(self) -> None:
        """Write to a temporary file, then rename it, so a crash leaves the old or the new."""
        data = {
            "version": FORMAT_VERSION,
            "settings": self.settings.to_dict(),
            "pages": [asdict(page) for page in self.pages],
        }
        path = self.directory / FILE_NAME
        temporary = path.with_name(FILE_NAME + ".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())  # or a power cut could rename an empty file into place
        os.replace(temporary, path)

    def next_load(self) -> int:
        return max((page.load for page in self.pages), default=0) + 1

    def add_side(self, scanned: ScannedSide, load: int) -> int:
        """Add an image as it arrives, save, and return its place in reading order.

        A face-up load arrives backwards, so each page goes in at the start of its
        own load. Earlier loads don't move.
        """
        page = Page(
            file=scanned.file,
            load=load,
            sheet=scanned.sheet,
            side=scanned.side,
            rotation=self.settings.rotation_for(scanned.side),
        )
        with self._lock:
            index = len(self.pages)
            if self.settings.loading is Loading.FACE_UP:
                index = next((i for i, p in enumerate(self.pages) if p.load == load), index)
            self.pages.insert(index, page)
            self.save()
            return index

    def replace_file(self, old: str, new: str) -> None:
        """Point pages at another copy of the same image."""
        with self._lock:
            self.pages = [replace(p, file=new) if p.file == old else p for p in self.pages]
            self.save()

    @property
    def kept_pages(self) -> list[Page]:
        return [page for page in self.pages if page.keep is not False]

    def set_keep(self, file: str, keep: bool) -> None:
        """Record whether a page that looks blank goes in the finished file."""
        with self._lock:
            self.pages = [replace(p, keep=keep) if p.file == file else p for p in self.pages]
            self.save()

    def add_unlisted(self) -> int:
        """Add images that arrived just before a crash, before they could be listed.

        They are taken to continue the last load. That is a guess if the crash came
        at the very start of a load, so tell the user to check where they landed.
        """
        listed = {Path(page.file).stem for page in self.pages}
        images = [name for _, name in raw_images(self.directory)]
        missing = [name for name in images if Path(name).stem not in listed]
        load = max(1, self.next_load() - 1)
        for name in missing:
            arrival = sum(page.load == load for page in self.pages)
            self.add_side(ScannedSide.arriving(name, arrival, self.settings), load)
        return len(missing)

    def change_settings(self, new: ScanSettings) -> None:
        """Change settings. Once there are pages, only the ones used for saving can change."""
        with self._lock:
            if self.pages:
                unlocked = {name: getattr(new, name) for name in OPEN_SETTINGS}
                if replace(self.settings, **unlocked) != new:
                    raise ValueError("Scan settings can't change after the first page.")
                turned = (new.rotate, new.turn_backs_opposite) != (
                    self.settings.rotate,
                    self.settings.turn_backs_opposite,
                )
                if turned:
                    self.pages = [replace(p, rotation=new.rotation_for(p.side)) for p in self.pages]
            self.settings = new
            self.save()
