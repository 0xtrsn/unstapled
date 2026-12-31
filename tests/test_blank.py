# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from unstapled.blank import looks_blank, marked_share

LETTER = (2550, 3300)


def page(tmp_path: Path, paper: str, mode: str = "RGB") -> tuple[Image.Image, Path]:
    return Image.new(mode, LETTER, paper), tmp_path / "page.png"


@pytest.mark.parametrize("paper", ["white", "#e6e6e6", "#f5e79e"])
def test_plain_paper_is_blank(tmp_path: Path, paper: str) -> None:
    image, path = page(tmp_path, paper)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 40, 3300), "black")  # a shadow down the edge
    for i in range(50):  # specks of dust
        draw.point((300 + 37 * i, 400 + 53 * i), "black")
    image.save(path)
    assert looks_blank(path, 300)


@pytest.mark.parametrize("ink", ["black", "#c0c0c0"])
def test_a_line_of_text_is_not_blank(tmp_path: Path, ink: str) -> None:
    """Even one as faint as an old receipt."""
    image, path = page(tmp_path, "white")
    ImageDraw.Draw(image).text((400, 400), "Total due: $41.17, thank you", ink, font_size=60)
    image.save(path)
    assert not looks_blank(path, 300)


def test_black_and_white_scans(tmp_path: Path) -> None:
    image, path = page(tmp_path, "white", "1")
    image.save(path)
    assert marked_share(path, 300) == 0
    ImageDraw.Draw(image).rectangle((400, 400, 900, 600), 0)
    image.save(path)
    assert not looks_blank(path, 300)
