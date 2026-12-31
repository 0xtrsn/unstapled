# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from PIL import Image

from unstapled import scanner as scanner_module

DEVICE = "fujitsu:ScanSnap iX500:000000"

STATE: dict[str, Any] = {
    "found_by": "any",  # "any", "full" (only the slow search) or "none"
    "sheets": [],  # [front, back] printed page numbers, in reading order
    "face_up": True,  # how the paper was really loaded
    "blank": [],  # printed page numbers with nothing on them
    "needs_turn": 0,  # degrees clockwise that would put the fronts upright
    "button": [False],
    "fail_opens": 0,
    "hang_after": None,  # these three count sides
    "jam_after": None,
    "cut_short_after": None,
    "ignore_terminate": False,
    "seconds_per_side": 0,
}


class FakeScanner:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.set()

    def set(self, **changes: Any) -> None:  # noqa: ANN401
        """Replace the state. Anything not named goes back to normal."""
        (self.home / "state.json").write_text(json.dumps({**STATE, **changes}))

    def calls(self) -> list[dict[str, Any]]:
        path = self.home / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def running(self) -> list[int]:
        """Processes that were started and are still alive."""
        return [call["pid"] for call in self.calls() if _alive(call["pid"])]


def _alive(pid: int) -> bool:
    try:
        # A zombie has ended, whether or not anything has collected it.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def printed_page(image: Path | Image.Image) -> int:
    """The page number on the paper in one of the fake scanner's images."""
    if isinstance(image, Path):
        with Image.open(image) as opened:
            return printed_page(opened.convert("L"))
    level = image.convert("L").getpixel((image.width // 2, image.height // 2))
    return round((level - 100) / 10)


def is_upright(image: Image.Image) -> bool:
    """Whether the black block is in the top left corner, and only there."""
    gray, (w, h) = image.convert("L"), image.size
    corners = [(10, 10), (w - 10, 10), (10, h - 10), (w - 10, h - 10)]
    return [gray.getpixel(corner) < 60 for corner in corners] == [True, False, False, False]


def pdf_pages(path: Path) -> list[Image.Image]:
    """Each page as a reader would show it, turned by the PDF's own page setting."""
    pages = []
    with pikepdf.open(path) as pdf:
        for page in pdf.pages:
            (image,) = page.get_images().values()
            # /Rotate is clockwise, and Pillow's rotate is counterclockwise.
            turn = -int(page.get("/Rotate", 0))
            pages.append(pikepdf.PdfImage(image).as_pil_image().rotate(turn, expand=True))
    return pages


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeScanner:
    home = tmp_path / "fake"
    home.mkdir()
    fake_bin = Path(__file__).parent / "fake_bin"
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SCANNER", str(home))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("SANE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(scanner_module, "BUTTON_POLL_SECONDS", 0)
    return FakeScanner(home)
