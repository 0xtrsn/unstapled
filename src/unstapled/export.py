# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write pages out as PDF, PNG or JPG. Raw images are only ever read."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import img2pdf
import pikepdf
from PIL import Image

from unstapled.document import Page
from unstapled.settings import SaveAs, ScanSettings

PDF_JPG_QUALITY = 90
JPG_QUALITY = 95
MERGE_AT_ONCE = 100  # each part is an open file, and the system limits those

# The longest sheet at 600 dpi is about 106 million pixels, which Pillow's default
# would call a possible attack.
Image.MAX_IMAGE_PIXELS = 250_000_000

# Pillow's names turn counterclockwise. Rotation here is clockwise.
_TURN = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


class SaveError(Exception):
    """Saving failed. The message is written for the user."""


def write(
    pages: list[Page],
    source: Path,
    settings: ScanSettings,
    target: Path,
    on_page: Callable[[], None] = lambda: None,
) -> Path:
    """Write one document into the empty folder `target`, check it, and return it.

    The result is a file, or a folder of images if there are several.
    """
    if settings.save_as is SaveAs.PDF:
        return _write_pdf(pages, source, settings, target, on_page)
    ending = f".{settings.save_as}"
    folder = target / "pages"
    folder.mkdir()
    for number, page in enumerate(pages, start=1):
        _write_image(source / page.file, folder / f"{number:03d}{ending}", page.rotation, settings)
        on_page()
    written = sorted(folder.iterdir())
    if len(written) != len(pages):
        raise SaveError(f"{len(written)} of {len(pages)} pages were written.")
    for path in written:
        with Image.open(path) as image:
            image.verify()
    return folder if len(pages) > 1 else written[0]


def image_dpi(image: Image.Image, settings: ScanSettings) -> tuple[float, float]:
    x, y = image.info.get("dpi", (settings.resolution, settings.resolution))
    return float(x), float(y)  # TIFF gives fractions


def _refuse_alpha(image: Image.Image, path: Path) -> None:
    if image.has_transparency_data:
        raise SaveError(
            f"{path.name} has transparent areas, which this format can't store. Scans never do, "
            "so the raw image was probably edited. Save as PNG instead."
        )


def _write_image(source: Path, target: Path, rotation: int, settings: ScanSettings) -> None:
    if settings.save_as is SaveAs.PNG and not rotation and source.suffix == ".png":
        shutil.copyfile(source, target)
        return
    with Image.open(source) as image:
        dpi = image_dpi(image, settings)
        turned = image.transpose(_TURN[rotation]) if rotation else image
        if settings.save_as is SaveAs.JPG:
            _refuse_alpha(image, source)
            turned.save(target, quality=JPG_QUALITY, dpi=dpi)
        else:
            turned.save(target, dpi=dpi)


def _write_pdf(
    pages: list[Page],
    source: Path,
    settings: ScanSettings,
    target: Path,
    on_page: Callable[[], None],
) -> Path:
    # One small PDF per page, then a merge. Handing img2pdf everything at once would
    # hold every image in memory, which is over a gigabyte for a color manual.
    parts = []
    for number, page in enumerate(pages, start=1):
        part = target / f"part{number}.pdf"
        _write_pdf_page(source / page.file, part, page.rotation, settings)
        parts.append(part)
        on_page()
    result = target / "document.pdf"
    _merge(parts, result)
    with pikepdf.open(result) as pdf:
        if len(pdf.pages) != len(pages):
            raise SaveError(f"The PDF has {len(pdf.pages)} pages instead of {len(pages)}.")
    return result


def _write_pdf_page(source: Path, part: Path, rotation: int, settings: ScanSettings) -> None:
    with Image.open(source) as image:
        _refuse_alpha(image, source)
        x_dpi, y_dpi = image_dpi(image, settings)
        if settings.smaller_pdf:
            source = part.with_suffix(".jpg")
            image.save(source, quality=PDF_JPG_QUALITY, dpi=(x_dpi, y_dpi))
        elif source.suffix != ".png":
            # A page that never got converted. PNG goes into a PDF as it is.
            source = part.with_suffix(".png")
            image.save(source, dpi=(x_dpi, y_dpi))
    # img2pdf assumes 96 dpi when an image doesn't say, so it is always told.
    layout = img2pdf.get_fixed_dpi_layout_fun((x_dpi, y_dpi))
    with part.open("wb") as file:
        img2pdf.convert(str(source), layout_fun=layout, outputstream=file)
    if source.parent == part.parent:  # a temporary copy made above
        source.unlink()
    if rotation:
        # Turning the page, not the image, costs nothing in quality.
        with pikepdf.open(part, allow_overwriting_input=True) as pdf:
            pdf.pages[0].rotate(rotation, relative=False)
            pdf.save(part)


def _merge(parts: list[Path], result: Path) -> None:
    """Join PDFs and delete the parts."""
    if len(parts) > MERGE_AT_ONCE:
        groups = [parts[i : i + MERGE_AT_ONCE] for i in range(0, len(parts), MERGE_AT_ONCE)]
        joined = [group[0].with_suffix(".joined.pdf") for group in groups]
        for group, path in zip(groups, joined, strict=True):
            _merge(group, path)
        parts = joined
    opened = [pikepdf.open(part) for part in parts]
    try:
        with pikepdf.new() as pdf:
            for part in opened:
                pdf.pages.extend(part.pages)
            pdf.save(result)
    finally:
        for part in opened:
            part.close()
    for path in parts:
        path.unlink()
