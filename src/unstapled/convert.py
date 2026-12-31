# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repack scanned TIFFs as PNG while the feeder keeps running.

scanimage can write PNG itself, but it compresses each page before asking for the
next, which slows the feeder. It also crashes when the scanner senses the page length
(--ald) and the format is PNG. TIFF is uncompressed, so it has neither problem, but it
is about twice the size.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from types import TracebackType

from PIL import Image

from unstapled import export
from unstapled.document import Document

log = logging.getLogger(__name__)

# The lightest setting. On a real page it was over three times as fast as the usual one,
# for a file about a tenth bigger.
COMPRESSION = 1
ROWS_AT_ONCE = 256


class Converter:
    """Converts a document's images. Leaving the `with` block waits for the rest."""

    def __init__(self, document: Document) -> None:
        self.document = document
        # Each worker holds two copies of a page, and 600 dpi pages are over 100 MB.
        most = 2 if document.settings.resolution >= 600 else 3
        workers = max(1, min(most, (os.cpu_count() or 2) - 1))
        self._pool = ThreadPoolExecutor(workers)

    def __enter__(self) -> Converter:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        # After an error, leave the rest as TIFF. Everything can read those.
        self._pool.shutdown(cancel_futures=kind is not None)

    def add(self, file: str) -> None:
        if file.endswith(".tiff"):
            self._pool.submit(self._convert, file)

    def _convert(self, file: str) -> None:
        try:
            convert(self.document, file)
        except Exception:
            # Nothing is lost: the page still points at its TIFF.
            log.exception("Couldn't convert %s, so it stays as it is", file)


def convert(document: Document, file: str) -> None:
    """Replace one TIFF with a PNG of the same pixels.

    The TIFF goes last, once the PNG is checked, on the disk and in document.json.
    """
    source = document.directory / file
    target = source.with_suffix(".png")
    part = target.with_name(target.name + ".part")
    try:
        with Image.open(source) as image:
            dpi = export.image_dpi(image, document.settings)
            image.save(part, format="PNG", dpi=dpi, compress_level=COMPRESSION)
            with Image.open(part) as copy:
                if not _same_pixels(image, copy):
                    raise OSError(f"{part.name} doesn't match {file}")
        with part.open("rb") as written:
            os.fsync(written.fileno())
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    document.replace_file(file, target.name)
    source.unlink()


def _same_pixels(one: Image.Image, other: Image.Image) -> bool:
    if (one.size, one.mode) != (other.size, other.mode):
        return False
    for top in range(0, one.height, ROWS_AT_ONCE):
        box = (0, top, one.width, min(top + ROWS_AT_ONCE, one.height))
        if one.crop(box).tobytes() != other.crop(box).tobytes():
            return False
    return True
