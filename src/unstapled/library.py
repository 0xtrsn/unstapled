# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Where things go: the library's folders and names, and working folders for scans.

There is no database. Folders and documents are whatever is on disk, so changes made
in a file manager can't leave the app out of step.
"""

from __future__ import annotations

import contextlib
import filecmp
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from pathlib import Path

from unstapled import export
from unstapled.document import FILE_NAME, Document, DocumentError, Page, raw_images
from unstapled.export import SaveError
from unstapled.settings import NewDocument, ScanSettings

log = logging.getLogger(__name__)

RAW = "raw"
ENDINGS = (".pdf", ".png", ".jpg")
LONGEST_NAME = 200  # bytes; Linux allows 255, and numbers and endings need room
_DELETING = "deleting-"


def check_name(name: str) -> str:
    """Return a usable document or folder name, or raise ValueError with the reason."""
    name = name.strip()
    if not name:
        raise ValueError("Enter a name.")
    if "/" in name or not name.isprintable():
        raise ValueError("Names can't contain / or line breaks.")
    if name.startswith("."):
        raise ValueError("Names can't start with a dot.")
    if name.casefold() == RAW:
        raise ValueError(f"The name {name} is reserved for raw images.")
    if len(name.encode()) > LONGEST_NAME:
        raise ValueError("That name is too long.")
    return name


@dataclass(frozen=True)
class _Prepared:
    """A document written and checked, but not yet given its place in the library."""

    file: Path | None  # None if the user removed all its pages
    raw: Path | None


class Library:
    def __init__(self, root: Path) -> None:
        self.root = root

    def folders(self) -> list[str]:
        if not self.root.is_dir():
            return []
        names = [
            path.name
            for path in self.root.iterdir()
            if path.is_dir() and path.name != RAW and not path.name.startswith(".")
        ]
        return sorted(names, key=str.casefold)

    def create_folder(self, name: str) -> str:
        name = check_name(name)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            (self.root / name).mkdir()
        except FileExistsError:
            raise ValueError(f"{name} already exists.") from None
        return name

    def save(
        self,
        document: Document,
        folder: str | None = None,
        name: str = "",
        today: date | None = None,
        on_progress: Callable[[int, int], None] = lambda done, total: None,
    ) -> list[Path]:
        """Save a scan as one document, or one per sheet, and return what was written.

        Everything is written and checked before anything gets its final name, so a
        full disk can't leave half a pile filed. The working folder isn't touched.
        """
        if not document.kept_pages:
            raise SaveError("Every page was removed, so there is nothing to save.")
        name = check_name(name) if name.strip() else ""
        where = self.root / check_name(folder) if folder else self.root
        total, done = len(document.kept_pages), 0

        def count() -> None:
            nonlocal done
            done += 1
            on_progress(done, total)

        try:
            where.mkdir(parents=True, exist_ok=True)
            # Inside the destination, so the last step is a rename and not a copy.
            with tempfile.TemporaryDirectory(prefix=".unstapled-", dir=where) as temporary:
                prepared = []
                for number, pages in enumerate(_split(document)):
                    place = Path(temporary, str(number))
                    place.mkdir()
                    prepared.append(_prepare(document, pages, place, count))
                return _publish(prepared, where, name, today or date.today())
        except (OSError, ValueError, SaveError, export.pikepdf.PdfError) as error:
            raise SaveError(
                f"Couldn't save the document: {error} Your pages are safe in {document.directory}"
            ) from error


def _split(document: Document) -> list[list[Page]]:
    """Pages of each document to save, in reading order.

    Load mode needs nothing here: each load is saved before the next one starts, and
    loads added after a problem belong to the same document.
    """
    if document.settings.new_document is not NewDocument.SHEET:
        return [document.pages]
    return [list(pages) for _, pages in groupby(document.pages, lambda p: (p.load, p.sheet))]


def _prepare(
    document: Document, pages: list[Page], place: Path, on_page: Callable[[], None]
) -> _Prepared:
    settings, source = document.settings, document.directory
    kept = [page for page in pages if page.keep is not False]
    file = None
    if kept:
        written = place / "written"
        written.mkdir()
        file = export.write(kept, source, settings, written, on_page)
        for path in [file] if file.is_file() else file.iterdir():
            _flush(path)
    raw = None
    if settings.keep_raw:
        raw = place / RAW
        raw.mkdir()
        for page in pages:
            _duplicate(source / page.file, raw / page.file)
        Document(raw, settings, pages).save()
    return _Prepared(file, raw)


def _flush(path: Path) -> None:
    """Make sure it is on the disk, since the raw images may be deleted next."""
    with path.open("rb") as file:
        os.fsync(file.fileno())


def _duplicate(source: Path, target: Path) -> None:
    """Give a raw image a second name, or copy it if that means another disk."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)
        _flush(target)
        if not filecmp.cmp(source, target, shallow=False):
            raise SaveError(f"{source.name} didn't copy correctly.") from None


def _publish(prepared: list[_Prepared], where: Path, name: str, today: date) -> list[Path]:
    saved: list[Path] = []
    refused: set[str] = set()
    for item in prepared:
        if item.file is None and item.raw is None:
            continue
        while True:
            chosen = _free_name(_taken(where) | refused, name, today)
            try:
                path = _place(item, where, chosen)
            except FileExistsError:
                # Something appeared since we looked, or the disk ignores case.
                refused.add(chosen)
                continue
            if path is not None:
                saved.append(path)
            break
    return saved


def _taken(where: Path) -> set[str]:
    """Names in use, whatever the type. Truck.png would be confusing beside Truck.pdf."""
    names = set()
    for path in where.iterdir():
        is_document = path.suffix.lower() in ENDINGS and not path.is_dir()
        names.add(path.stem if is_document else path.name)
    if (where / RAW).is_dir():
        names.update(path.name for path in (where / RAW).iterdir())
    return names


def _free_name(taken: set[str], name: str, today: date) -> str:
    if name and name not in taken:
        return name
    base = name or today.isoformat()
    # One past the highest, not the first gap: a new scan then always sorts last, and
    # a deleted document's number doesn't come back meaning something else.
    pattern = re.compile(re.escape(base) + r" (\d{3,})")
    used = [int(m[1]) for other in taken if (m := pattern.fullmatch(other))]
    return f"{base} {max([1 if name else 0, *used]) + 1:03d}"


def _place(item: _Prepared, where: Path, name: str) -> Path | None:
    """Move a document to its final name. FileExistsError if anything is there already.

    A plain rename would silently replace an existing file. Creating an empty one
    first fails if the name is taken, and works on every kind of disk.
    """
    raw = where / RAW / name
    if item.raw is not None:
        raw.parent.mkdir(exist_ok=True)
        raw.mkdir()
    path = None
    try:
        if item.file is not None:
            is_folder = item.file.is_dir()
            path = where / (name if is_folder else name + item.file.suffix)
            if is_folder:
                path.mkdir()
            else:
                path.open("x").close()
            try:
                os.replace(item.file, path)  # a folder may replace an empty folder
            except OSError:
                path.rmdir() if is_folder else path.unlink()
                raise
    except OSError:
        if item.raw is not None:
            raw.rmdir()
        raise
    if item.raw is not None:
        os.replace(item.raw, raw)
    for folder in {where, raw.parent if item.raw else where}:
        descriptor = os.open(folder, os.O_RDONLY)
        with contextlib.suppress(OSError):  # some network disks can't
            os.fsync(descriptor)
        os.close(descriptor)
    return path


# Working folders


@dataclass(frozen=True)
class Unsaved:
    """A scan left behind by a crash or a failed save."""

    directory: Path
    document: Document | None  # None if document.json can't be read
    problem: str = ""


class WorkArea:
    """Folders in the user's cache where scans live until they are saved."""

    def __init__(self, root: Path | None = None) -> None:
        if root is None:
            cache = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
            root = Path(cache) / "unstapled" / "scans"
        self.root = root

    def start(self, settings: ScanSettings) -> Document:
        self.root.mkdir(parents=True, exist_ok=True)
        prefix = f"{date.today().isoformat()}-"
        return Document.create(Path(tempfile.mkdtemp(prefix=prefix, dir=self.root)), settings)

    def remove(self, directory: Path) -> None:
        """Delete a working folder. Only for one that is saved, empty or discarded.

        Renaming first means an interrupted delete can't look like a damaged scan.
        """
        if directory.parent != self.root:
            raise ValueError(f"{directory} isn't a working folder")
        doomed = directory
        if not directory.name.startswith(_DELETING):
            doomed = directory.with_name(_DELETING + directory.name)
            directory.rename(doomed)
        shutil.rmtree(doomed, ignore_errors=True)

    def unsaved(self) -> list[Unsaved]:
        """Scans to offer to recover, oldest first. Call it before starting a new one.

        Also tidies away folders that hold no images.
        """
        if not self.root.is_dir():
            return []
        found = []
        for directory in sorted(path for path in self.root.iterdir() if path.is_dir()):
            if directory.name.startswith(_DELETING):
                self.remove(directory)
            elif raw_images(directory):
                try:
                    found.append(Unsaved(directory, Document.open(directory)))
                except DocumentError as error:
                    found.append(Unsaved(directory, None, str(error)))
            elif {path.name for path in directory.iterdir()} <= {FILE_NAME, FILE_NAME + ".tmp"}:
                self.remove(directory)
        return found
