# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
import json
from dataclasses import replace
from pathlib import Path

import pytest

from unstapled import document as document_module
from unstapled.document import Document, DocumentError, ScannedSide
from unstapled.settings import Color, ExactSize, SaveAs, ScanSettings, Side


def add_sheet(document: Document, number: int, load: int) -> None:
    """Add a face-up sheet, whose back arrives first."""
    document.add_side(ScannedSide(f"{number:04d}.png", number, Side.BACK), load)
    document.add_side(ScannedSide(f"{number + 1:04d}.png", number, Side.FRONT), load)


def test_survives_closing_and_reopening(tmp_path: Path) -> None:
    settings = ScanSettings(rotate=90, exact_size=ExactSize(160, 430))
    document = Document.create(tmp_path / "doc", settings)
    add_sheet(document, 1, 1)
    # No explicit save: every page must be on disk as soon as it's added.
    again = Document.open(tmp_path / "doc")
    assert again.settings == settings
    assert again.pages == document.pages
    assert [(p.file, p.rotation) for p in again.pages] == [("0002.png", 90), ("0001.png", 270)]
    assert again.next_load() == 2


def test_failed_write_leaves_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    add_sheet(document, 1, 1)

    def full(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(document_module.os, "fsync", full)
    with pytest.raises(OSError):
        document.add_side(ScannedSide("0003.png", 2, Side.BACK), 1)
    assert len(Document.open(tmp_path / "doc").pages) == 2


def test_wont_start_in_a_folder_with_files(tmp_path: Path) -> None:
    (tmp_path / "0001.png").write_bytes(b"someone's scan")
    with pytest.raises(DocumentError):
        Document.create(tmp_path, ScanSettings())
    assert [p.name for p in tmp_path.iterdir()] == ["0001.png"]


def test_changing_rotation_turns_pages_already_scanned(tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    add_sheet(document, 1, 1)
    document.change_settings(replace(document.settings, rotate=90, save_as=SaveAs.PNG))
    assert [p.rotation for p in Document.open(tmp_path / "doc").pages] == [90, 270]


def test_scan_settings_lock_after_the_first_page(tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    document.change_settings(replace(document.settings, color=Color.GRAY))
    add_sheet(document, 1, 1)
    with pytest.raises(ValueError):
        document.change_settings(replace(document.settings, color=Color.COLOR))
    assert document.settings.color is Color.GRAY


@pytest.mark.parametrize("change", [{"version": 99}, {"pages": [{"file": "x.png"}]}, {"pages": 3}])
def test_unusable_files_are_explained(tmp_path: Path, change: dict[str, object]) -> None:
    Document.create(tmp_path / "doc", ScanSettings())
    path = tmp_path / "doc" / "document.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}))
    with pytest.raises(DocumentError):
        Document.open(tmp_path / "doc")


def test_image_names_cant_leave_the_folder(tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    document.add_side(ScannedSide("../other.png", 1, Side.FRONT), 1)
    with pytest.raises(DocumentError):
        Document.open(tmp_path / "doc")
