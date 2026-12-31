# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
import json
from pathlib import Path

import pytest
from PIL import Image

from conftest import DEVICE, FakeScanner, printed_page
from unstapled import convert as convert_module
from unstapled.convert import Converter, convert
from unstapled.document import Document, ScannedSide
from unstapled.scanner import Scanner
from unstapled.settings import Color, PageSize, ScanSettings


def scan(fake: FakeScanner, folder: Path, **settings: object) -> Document:
    document = Document.create(folder, ScanSettings(**settings))
    fake.set(sheets=[[1, 2], [3, 4], [5, 6]])
    add = lambda side: document.add_side(side, 1)  # noqa: E731
    Scanner(DEVICE).run_load(document.settings, folder, add)
    return document


def files(document: Document) -> list[str]:
    return sorted(path.name for path in document.directory.iterdir())


@pytest.mark.parametrize("color", list(Color))
def test_pixels_and_dpi_survive(fake: FakeScanner, tmp_path: Path, color: Color) -> None:
    document = scan(fake, tmp_path / "doc", color=color)
    before = {}
    for page in document.pages:
        with Image.open(document.directory / page.file) as image:
            assert image.format == "TIFF"
            before[Path(page.file).stem] = (image.mode, image.size, image.tobytes())
    with Converter(document) as converter:
        for page in list(document.pages):
            converter.add(page.file)
    assert files(document) == [f"{n:04d}.png" for n in range(1, 7)] + ["document.json"]
    assert Document.open(document.directory).pages == document.pages
    for page in document.pages:
        with Image.open(document.directory / page.file) as image:
            assert (image.mode, image.size, image.tobytes()) == before[Path(page.file).stem]
            assert image.info["dpi"] == pytest.approx((300, 300), abs=0.01)


def test_order_survives_converting_during_a_load(fake: FakeScanner, tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings(page_size=PageSize.AUTO_LENGTH))
    for _ in range(2):
        fake.set(sheets=[[n, n + 1] for n in range(1, 11, 2)])
        load = document.next_load()
        with Converter(document) as converter:

            def add(side: ScannedSide, load: int = load) -> None:
                document.add_side(side, load)
                converter.add(side.file)

            Scanner(DEVICE).run_load(document.settings, document.directory, add)
    order = [printed_page(document.directory / page.file) for page in document.pages]
    assert order == list(range(1, 11)) * 2
    assert [page.load for page in document.pages] == [1] * 10 + [2] * 10
    assert all(page.file.endswith(".png") for page in document.pages)


@pytest.mark.parametrize("trouble", ["different", "disk full"])
def test_a_failed_conversion_keeps_the_scan(
    fake: FakeScanner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    document = scan(fake, tmp_path / "doc")
    before = files(document)

    def full(*_: object) -> None:
        raise OSError("No space left on device")

    if trouble == "different":
        monkeypatch.setattr(convert_module, "_same_pixels", lambda one, other: False)
    else:
        monkeypatch.setattr(convert_module.os, "fsync", full)
    with Converter(document) as converter:
        for page in document.pages:
            converter.add(page.file)
    assert files(document) == before
    assert all(page.file.endswith(".tiff") for page in document.pages)


def test_one_wrong_pixel_is_noticed() -> None:
    image = Image.new("RGB", (40, 600), "white")
    other = image.copy()
    assert convert_module._same_pixels(image, other)
    other.putpixel((39, 599), (255, 255, 254))
    assert not convert_module._same_pixels(image, other)


def test_a_crash_between_steps_doesnt_repeat_a_page(fake: FakeScanner, tmp_path: Path) -> None:
    document = scan(fake, tmp_path / "doc")
    path = document.directory / "document.json"
    before = json.loads(path.read_text())
    tiff = (document.directory / "0001.tiff").read_bytes()
    convert(document, "0001.tiff")
    (document.directory / "0001.tiff").write_bytes(tiff)  # not deleted yet
    assert Document.open(document.directory).add_unlisted() == 0
    path.write_text(json.dumps(before))  # not even listed yet
    assert Document.open(document.directory).add_unlisted() == 0
