# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Spot pages that look blank, so the user can be asked about them."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

MARGIN = 0.03  # edges are ignored: they catch shadows and the feeder's rollers
WORKING_DPI = 75  # averaging down to this hides paper grain and dust
DIFFERENCE = 20  # levels away from the paper's own, out of 255
# Share of the page that may differ and still look blank. This is a guess until
# it is checked against real pages. It leans toward asking: a page with only a page
# number on it is flagged too.
BLANK_BELOW = 0.001


def marked_share(path: Path, dpi: int) -> float:
    """How much of the page differs from the paper, from 0 to 1.

    The paper is whatever level is most typical, so colored paper counts as blank,
    and so does the gray cast a scanner gives white paper.
    """
    with Image.open(path) as image:
        gray = image.convert("L")
    gray = gray.reduce(max(1, dpi // WORKING_DPI))
    x, y = int(gray.width * MARGIN), int(gray.height * MARGIN)
    counts = gray.crop((x, y, gray.width - x, gray.height - y)).histogram()
    total = sum(counts)
    seen, paper = 0, 0
    for paper, count in enumerate(counts):  # noqa: B007
        seen += count
        if seen * 2 >= total:
            break
    return sum(n for level, n in enumerate(counts) if abs(level - paper) > DIFFERENCE) / total


def looks_blank(path: Path, dpi: int) -> bool:
    return marked_share(path, dpi) < BLANK_BELOW
