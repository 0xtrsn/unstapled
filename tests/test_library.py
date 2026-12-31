# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from dataclasses import replace
from datetime import date
from pathlib import Path

import pikepdf
import pytest
from PIL import Image

from conftest import DEVICE, FakeScanner, is_upright, pdf_pages, printed_page
from unstapled import export
from unstapled import library as library_module
from unstapled.convert import convert
from unstapled.document import Document, ScannedSide
from unstapled.export import SaveError
from unstapled.library import Library, WorkArea, check_name
from unstapled.scanner import Scanner
from unstapled.settings import Color, NewDocument, PdfQuality, SaveAs, ScanSettings, Side

DAY = date(2026, 1, 15)


def scan(
    fake: FakeScanner,
    work: Path,
    settings: ScanSettings,
    sheets: list[list[int]],
    needs_turn: int = 0,
    converted: bool = True,
) -> Document:
    document = WorkArea(work).start(settings)
    fake.set(sheets=sheets, needs_turn=needs_turn)
    add = lambda side: document.add_side(side, 1)  # noqa: E731
    Scanner(DEVICE).run_load(settings, document.directory, add)
    if converted:
        for page in list(document.pages):
            convert(document, page.file)
    return document


def names(folder: Path) -> list[str]:
    """Everything below a folder, hidden files included."""
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path / "library")


# Formats


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("quality", list(PdfQuality))
def test_pdf_pages_are_upright_and_in_order(
    fake: FakeScanner, tmp_path: Path, library: Library, rotate: int, quality: PdfQuality
) -> None:
    settings = ScanSettings(rotate=rotate, pdf_quality=quality)
    document = scan(fake, tmp_path / "work", settings, [[1, 2], [3, 4]], needs_turn=rotate)
    (path,) = library.save(document, "Manuals", "Truck")
    assert path == library.root / "Manuals" / "Truck.pdf"
    pages = pdf_pages(path)
    assert [printed_page(page) for page in pages] == [1, 2, 3, 4]
    assert all(is_upright(page) and page.size == (40, 60) for page in pages)


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("save_as", [SaveAs.PNG, SaveAs.JPG])
def test_images_are_upright_and_in_order(
    fake: FakeScanner, tmp_path: Path, library: Library, rotate: int, save_as: SaveAs
) -> None:
    settings = ScanSettings(rotate=rotate, save_as=save_as)
    document = scan(fake, tmp_path / "work", settings, [[1, 2], [3, 4]], needs_turn=rotate)
    (path,) = library.save(document, "Manuals", "Truck")
    assert names(path) == [f"{number:03d}.{save_as}" for number in range(1, 5)]
    for number, file in enumerate(sorted(path.iterdir()), start=1):
        with Image.open(file) as image:
            assert printed_page(image) == number
            assert is_upright(image) and image.size == (40, 60)
            assert image.info["dpi"] == pytest.approx((300, 300), abs=0.01)


def test_wrong_rotation_would_be_noticed(
    fake: FakeScanner, tmp_path: Path, library: Library
) -> None:
    settings = ScanSettings(rotate=90, turn_backs_opposite=False)
    document = scan(fake, tmp_path / "work", settings, [[1, 2]], needs_turn=90)
    (path,) = library.save(document)
    assert [is_upright(page) for page in pdf_pages(path)] == [True, False]


@pytest.mark.parametrize("save_as", [SaveAs.PNG, SaveAs.JPG])
def test_one_page_is_a_file_not_a_folder(
    fake: FakeScanner, tmp_path: Path, library: Library, save_as: SaveAs
) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(save_as=save_as), [[1, 2]])
    document.set_keep("0001.png", False)
    (path,) = library.save(document, name="Card")
    assert names(library.root) == [f"Card.{save_as}"]
    assert printed_page(path) == 1


def test_pdf_size_matches_the_paper(fake: FakeScanner, tmp_path: Path, library: Library) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(resolution=150), [[1, 2]])
    (path,) = library.save(document)
    with pikepdf.open(path) as pdf:
        box = [float(edge) for edge in pdf.pages[0].mediabox]
    assert box == pytest.approx([0, 0, 40 * 72 / 150, 60 * 72 / 150], abs=0.01)


def test_pdf_size_without_dpi_in_the_image(tmp_path: Path, library: Library) -> None:
    document = WorkArea(tmp_path / "work").start(ScanSettings(resolution=600))
    Image.new("RGB", (600, 1200)).save(document.directory / "0001.png")
    document.add_side(ScannedSide("0001.png", 1, Side.FRONT), 1)
    (path,) = library.save(document)
    with pikepdf.open(path) as pdf:
        assert [float(e) for e in pdf.pages[0].mediabox] == pytest.approx([0, 0, 72, 144])


@pytest.mark.parametrize(
    ("changes", "jpg", "bits"),
    [
        ({}, True, 8),
        ({"keep_raw": True}, False, 8),
        ({"keep_raw": True, "pdf_quality": PdfQuality.SMALLER}, True, 8),
        ({"pdf_quality": PdfQuality.LOSSLESS}, False, 8),
        ({"color": Color.GRAY}, True, 8),
        ({"color": Color.BLACK_AND_WHITE}, False, 1),
        ({"color": Color.BLACK_AND_WHITE, "pdf_quality": PdfQuality.SMALLER}, False, 1),
    ],
)
def test_how_pdf_pages_are_stored(
    fake: FakeScanner,
    tmp_path: Path,
    library: Library,
    changes: dict[str, object],
    jpg: bool,
    bits: int,
) -> None:
    settings = replace(ScanSettings(), **changes)
    document = scan(fake, tmp_path / "work", settings, [[1, 2]])
    (path,) = library.save(document)
    with pikepdf.open(path) as pdf:
        (image,) = pdf.pages[0].get_images().values()
        assert (image.Filter == "/DCTDecode") is jpg
        assert image.BitsPerComponent == bits
        if not jpg:
            shown = pikepdf.PdfImage(image).as_pil_image().convert("RGB")
            with Image.open(document.directory / document.pages[0].file) as raw:
                assert shown.tobytes() == raw.convert("RGB").tobytes()


def test_transparency_is_explained(tmp_path: Path, library: Library) -> None:
    document = WorkArea(tmp_path / "work").start(ScanSettings())
    Image.new("RGBA", (40, 60)).save(document.directory / "0001.png")
    document.add_side(ScannedSide("0001.png", 1, Side.FRONT), 1)
    with pytest.raises(SaveError, match="transparent"):
        library.save(document)
    assert names(library.root) == []


def test_many_pages_merge_in_order(
    fake: FakeScanner, tmp_path: Path, library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "MERGE_AT_ONCE", 3)
    sheets = [[n, n + 1] for n in range(1, 11, 2)]
    document = scan(fake, tmp_path / "work", ScanSettings(), sheets)
    progress: list[tuple[int, int]] = []
    (path,) = library.save(document, on_progress=lambda *step: progress.append(step))
    assert [printed_page(page) for page in pdf_pages(path)] == list(range(1, 11))
    assert progress == [(n, 10) for n in range(1, 11)]


# Raw images


def test_raw_images_land_beside_the_document(
    fake: FakeScanner, tmp_path: Path, library: Library
) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(keep_raw=True), [[1, 2]])
    before = {page.file: (document.directory / page.file).read_bytes() for page in document.pages}
    library.save(document, "Manuals", "Truck")
    raw = library.root / "Manuals" / "raw" / "Truck"
    assert names(library.root / "Manuals") == [
        "Truck.pdf",
        "raw",
        "raw/Truck",
        *(f"raw/Truck/{name}" for name in ("0001.png", "0002.png", "document.json")),
    ]
    assert {name: (raw / name).read_bytes() for name in before} == before
    assert Document.open(raw).pages == document.pages


def test_raw_images_copy_when_the_library_is_on_another_disk(
    fake: FakeScanner, tmp_path: Path, library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise OSError("Invalid cross-device link")

    monkeypatch.setattr(library_module.os, "link", refuse)
    document = scan(fake, tmp_path / "work", ScanSettings(keep_raw=True), [[1, 2]])
    library.save(document, name="Truck")
    assert printed_page(library.root / "raw" / "Truck" / document.pages[0].file) == 1


def test_a_removed_page_stays_in_raw(fake: FakeScanner, tmp_path: Path, library: Library) -> None:
    settings = ScanSettings(keep_raw=True, new_document=NewDocument.SHEET)
    document = scan(fake, tmp_path / "work", settings, [[1, 2], [3, 4]])
    for page in document.pages:
        document.set_keep(page.file, keep=page.sheet == 1)  # sheet 1 is the bottom one
    saved = library.save(document, name="Slip")
    # The top sheet has no document, but its raw images must not vanish.
    assert [path.name for path in saved] == ["Slip 002.pdf"]
    assert {path.name for path in (library.root / "raw").iterdir()} == {"Slip", "Slip 002"}


# Names


def test_blank_names_use_the_date(fake: FakeScanner, tmp_path: Path, library: Library) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(), [[1, 2]])
    for number in (1, 2):
        (path,) = library.save(document, "Receipts", today=DAY)
        assert path.name == f"2026-01-15 {number:03d}.pdf"
    # A deleted number in the middle isn't used again.
    (library.root / "Receipts" / "2026-01-15 001.pdf").unlink()
    assert library.save(document, "Receipts", today=DAY)[0].name == "2026-01-15 003.pdf"


@pytest.mark.parametrize("existing", ["Truck.pdf", "Truck.png", "Truck.JPG", "Truck", "raw/Truck"])
def test_taken_names_get_a_number(
    fake: FakeScanner, tmp_path: Path, library: Library, existing: str
) -> None:
    there = library.root / existing
    if there.suffix:
        there.parent.mkdir(parents=True)
        there.write_text("precious")
    else:
        there.mkdir(parents=True)
    document = scan(fake, tmp_path / "work", ScanSettings(), [[1, 2]])
    assert library.save(document, name="Truck")[0].name == "Truck 002.pdf"
    assert not there.suffix or there.read_text() == "precious"


@pytest.mark.parametrize("save_as", [SaveAs.PDF, SaveAs.PNG])
def test_never_overwrites_a_file_that_appears_at_the_last_moment(
    fake: FakeScanner,
    tmp_path: Path,
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    save_as: SaveAs,
) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(save_as=save_as, keep_raw=True), [[1, 2]])
    there = library.root / ("Truck.pdf" if save_as is SaveAs.PDF else "Truck")
    library.root.mkdir()
    there.write_text("precious")
    # As if the look around happened just before the file arrived.
    monkeypatch.setattr(library_module, "_taken", lambda where: set())
    (path,) = library.save(document, name="Truck")
    assert path.name.startswith("Truck 00")
    assert there.read_text() == "precious"
    assert [p.name for p in (library.root / "raw").iterdir()] == [path.name.removesuffix(".pdf")]


@pytest.mark.parametrize("bad", ["", "  ", "a/b", ".hidden", "raw", "RAW", "a\nb", "x" * 201])
def test_bad_names(library: Library, bad: str) -> None:
    with pytest.raises(ValueError):
        check_name(bad)
    with pytest.raises(ValueError):
        library.create_folder(bad)


def test_folders_come_from_the_disk(library: Library) -> None:
    assert library.folders() == []
    library.create_folder("Receipts")
    (library.root / "Manuals" / "Old").mkdir(parents=True)
    (library.root / "raw").mkdir()
    (library.root / ".trash").mkdir()
    (library.root / "loose.pdf").touch()
    assert library.folders() == ["Manuals", "Receipts"]
    with pytest.raises(ValueError, match="already exists"):
        library.create_folder("Receipts")


# Failure


@pytest.mark.parametrize("new_document", [NewDocument.STACK, NewDocument.SHEET])
def test_nothing_is_filed_unless_everything_can_be(
    fake: FakeScanner,
    tmp_path: Path,
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    new_document: NewDocument,
) -> None:
    settings = ScanSettings(new_document=new_document, keep_raw=True)
    document = scan(fake, tmp_path / "work", settings, [[1, 2], [3, 4]])
    before = names(document.directory)
    flush, calls = library_module._flush, []

    def fill_up(path: Path) -> None:
        calls.append(path)
        if new_document is NewDocument.STACK or len(calls) > 1:
            raise OSError("No space left on device")
        flush(path)

    monkeypatch.setattr(library_module, "_flush", fill_up)
    with pytest.raises(SaveError, match="No space left.*safe in"):
        library.save(document)
    assert names(library.root) == []
    assert names(document.directory) == before


def test_saved_files_have_ordinary_permissions(
    fake: FakeScanner, tmp_path: Path, library: Library
) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(keep_raw=True), [[1, 2]])
    library.save(document, name="Truck")
    mask = os.umask(0)
    os.umask(mask)
    assert (library.root / "Truck.pdf").stat().st_mode & 0o777 == 0o666 & ~mask
    assert (library.root / "raw" / "Truck").stat().st_mode & 0o777 == 0o777 & ~mask


# Working folders


def test_unsaved_scans_are_found_and_leftovers_tidied(fake: FakeScanner, tmp_path: Path) -> None:
    work = WorkArea(tmp_path / "work")
    assert work.unsaved() == []
    document = scan(fake, work.root, ScanSettings(), [[1, 2]])
    damaged = scan(fake, work.root, ScanSettings(), [[1, 2]])
    (damaged.directory / "document.json").write_text("{")
    work.start(ScanSettings())  # never got a page
    (work.root / "deleting-old").mkdir()
    (work.root / "deleting-old" / "0001.png").touch()

    found = {unsaved.directory: unsaved for unsaved in work.unsaved()}
    assert set(found) == {document.directory, damaged.directory}
    recovered = found[document.directory].document
    assert recovered and recovered.pages == document.pages
    assert found[damaged.directory].document is None
    assert "Couldn't read" in found[damaged.directory].problem
    assert {path for path in work.root.iterdir()} == set(found)


def test_only_working_folders_can_be_removed(tmp_path: Path) -> None:
    precious = tmp_path / "library"
    precious.mkdir()
    with pytest.raises(ValueError):
        WorkArea(tmp_path / "work").remove(precious)
    assert precious.exists()


def test_images_that_beat_the_crash_are_added_back(fake: FakeScanner, tmp_path: Path) -> None:
    document = scan(fake, tmp_path / "work", ScanSettings(rotate=90), [[1, 2], [3, 4]])
    path = document.directory / "document.json"
    data = json.loads(path.read_text())
    data["pages"] = data["pages"][1:]  # the last to arrive, first in reading order
    path.write_text(json.dumps(data))
    damaged = Document.open(document.directory)
    assert damaged.add_unlisted() == 1
    assert damaged.pages == document.pages
    assert damaged.add_unlisted() == 0


@pytest.mark.parametrize("save_as", [SaveAs.PDF, SaveAs.PNG, SaveAs.JPG])
@pytest.mark.parametrize("rotate", [0, 90])
@pytest.mark.parametrize("keep_raw", [False, True])
def test_pages_left_as_tiff_save_the_same(
    fake: FakeScanner,
    tmp_path: Path,
    library: Library,
    save_as: SaveAs,
    rotate: int,
    keep_raw: bool,
) -> None:
    settings = ScanSettings(save_as=save_as, rotate=rotate, keep_raw=keep_raw)
    document = scan(fake, tmp_path / "work", settings, [[1, 2]], rotate, converted=False)
    assert document.pages[0].file.endswith(".tiff")
    (path,) = library.save(document, name="Doc")
    if save_as is SaveAs.PDF:
        pages = pdf_pages(path)
    else:
        pages = [Image.open(file) for file in sorted(path.iterdir())]
        assert {page.format for page in pages} == {"JPEG" if save_as is SaveAs.JPG else "PNG"}
    assert [printed_page(page) for page in pages] == [1, 2]
    assert all(is_upright(page) for page in pages)
