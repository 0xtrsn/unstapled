# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import signal
import subprocess
import sys
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from conftest import DEVICE, FakeScanner, pdf_pages, printed_page
from unstapled import export
from unstapled.export import SaveError
from unstapled.library import Library, WorkArea
from unstapled.scanner import Scanner
from unstapled.session import BlanksFound, LoadReport, Session
from unstapled.settings import Color, Loading, NewDocument, SaveAs, ScanSettings


@pytest.fixture
def session(fake: FakeScanner, tmp_path: Path) -> Session:
    session = Session(Library(tmp_path / "library"), WorkArea(tmp_path / "work"), ScanSettings())
    session.name = "Doc"
    return session


def setup(session: Session, new_document: NewDocument, **changes: object) -> None:
    session.change_settings(replace(session.settings, new_document=new_document, **changes))


def load(session: Session) -> LoadReport:
    return session.run_load(Scanner(DEVICE), stall_seconds=1, retry_seconds=0)


def contents(session: Session) -> dict[str, list[int]]:
    """Printed page numbers in each saved PDF."""
    return {
        path.stem: [printed_page(page) for page in pdf_pages(path)]
        for path in sorted(session.library.root.glob("*.pdf"))
    }


def working_folders(session: Session) -> list[Path]:
    return list(session.work.root.iterdir()) if session.work.root.exists() else []


# The three modes


@pytest.mark.parametrize("loading", list(Loading))
def test_stack_is_one_document(session: Session, fake: FakeScanner, loading: Loading) -> None:
    setup(session, NewDocument.STACK, loading=loading)
    for sheets in ([[1, 2], [3, 4]], [[5, 6]]):
        fake.set(sheets=sheets, face_up=loading is Loading.FACE_UP)
        assert load(session).saved == []
    assert contents(session) == {}
    session.finish()
    assert contents(session) == {"Doc": [1, 2, 3, 4, 5, 6]}
    assert working_folders(session) == []


@pytest.mark.parametrize("loading", list(Loading))
def test_each_load_is_a_document(session: Session, fake: FakeScanner, loading: Loading) -> None:
    setup(session, NewDocument.LOAD, loading=loading)
    for sheets in ([[1, 2], [3, 4]], [[5, 6]]):
        fake.set(sheets=sheets, face_up=loading is Loading.FACE_UP)
        assert len(load(session).saved) == 1
    assert contents(session) == {"Doc": [1, 2, 3, 4], "Doc 002": [5, 6]}
    assert working_folders(session) == []


@pytest.mark.parametrize("loading", list(Loading))
def test_each_sheet_is_a_document(session: Session, fake: FakeScanner, loading: Loading) -> None:
    setup(session, NewDocument.SHEET, loading=loading)
    fake.set(sheets=[[1, 2], [3, 4], [5, 6]], face_up=loading is Loading.FACE_UP)
    load(session)
    # Numbered from the first in reading order, though face up it arrived last.
    assert contents(session) == {"Doc": [1, 2], "Doc 002": [3, 4], "Doc 003": [5, 6]}
    assert working_folders(session) == []


def test_receipt_leaves_only_the_finished_file(session: Session, fake: FakeScanner) -> None:
    """Goal 1 in the spec."""
    session.folder, session.name = "Receipts", ""
    setup(session, NewDocument.LOAD)
    fake.set(sheets=[[1, 2]])
    load(session)
    everything = [path for path in session.library.root.rglob("*") if path.is_file()]
    assert [path.name for path in everything] == [f"{date.today().isoformat()} 001.pdf"]


# Problems hold the document open


@pytest.mark.parametrize(
    "trouble", [{"hang_after": 2}, {"jam_after": 2}, {"cut_short_after": 3}], ids=str
)
@pytest.mark.parametrize("mode", [NewDocument.LOAD, NewDocument.SHEET])
def test_a_bad_load_waits_for_finish(
    session: Session, fake: FakeScanner, mode: NewDocument, trouble: dict[str, int]
) -> None:
    setup(session, mode)
    fake.set(sheets=[[1, 2], [3, 4], [5, 6]], **trouble)
    report = load(session)
    assert report.saved == [] and session.held
    assert contents(session) == {}

    # The rest goes into the same document, and still nothing is saved.
    fake.set(sheets=[[7, 8]])
    assert load(session).saved == []
    session.finish()
    if mode is NewDocument.LOAD:
        assert list(contents(session)) == ["Doc"]
        assert contents(session)["Doc"][-2:] == [7, 8]
    else:
        assert contents(session)["Doc 002"] in ([7, 8], [5, 6])
    assert working_folders(session) == []

    # Afterwards, saving is automatic again.
    fake.set(sheets=[[1, 2]])
    assert len(load(session).saved) == 1


def test_an_empty_load_leaves_nothing_open(session: Session) -> None:
    load(session)
    assert session.document is None
    assert working_folders(session) == []


@pytest.mark.parametrize("wrong_count", [False, True])
def test_a_failed_save_deletes_nothing(
    session: Session, fake: FakeScanner, monkeypatch: pytest.MonkeyPatch, wrong_count: bool
) -> None:
    setup(session, NewDocument.LOAD)
    fake.set(sheets=[[1, 2]])
    merge = export._merge

    def broken(parts: list[Path], result: Path) -> None:
        if not wrong_count:
            raise OSError("disk full")
        merge(parts[:1], result)

    with monkeypatch.context() as patch:
        patch.setattr(export, "_merge", broken)
        report = load(session)
    assert ("1 pages instead of 2" if wrong_count else "disk full") in report.error
    assert session.held and session.document
    assert str(session.document.directory) in report.error
    assert len(list(session.document.directory.glob("*.png"))) == 2
    assert list(session.library.root.iterdir()) == []
    session.finish()
    assert contents(session) == {"Doc": [1, 2]}


# Blank pages


def test_blanks_wait_for_an_answer(session: Session, fake: FakeScanner) -> None:
    setup(session, NewDocument.LOAD)
    fake.set(sheets=[[1, 2], [3, 4]], blank=[2, 4])
    report = load(session)
    assert report.saved == [] and contents(session) == {}
    assert [page.side for page in report.blanks] == ["back", "back"]
    # Another receipt mustn't join this one while the question is open.
    with pytest.raises(ValueError):
        load(session)

    session.decide(report.blanks[0], keep=False)
    with pytest.raises(BlanksFound) as asked:
        session.finish()
    assert asked.value.pages == report.blanks[1:]
    session.decide(report.blanks[1], keep=True)
    session.finish()
    assert contents(session) == {"Doc": [1, 3, 4]}
    assert working_folders(session) == []


def test_removing_every_page_saves_and_deletes_nothing(session: Session, fake: FakeScanner) -> None:
    fake.set(sheets=[[1, 2]], blank=[1, 2])
    load(session)
    for page in session.undecided_blanks():
        session.decide(page, keep=False)
    with pytest.raises(SaveError, match="Every page was removed"):
        session.finish()
    assert len(working_folders(session)) == 1


# Settings and recovery


def test_settings_that_can_change_before_saving(session: Session, fake: FakeScanner) -> None:
    fake.set(sheets=[[1, 2]])
    load(session)
    session.change_settings(replace(session.settings, save_as=SaveAs.PNG))
    with pytest.raises(ValueError):
        session.change_settings(replace(session.settings, color=Color.GRAY))
    session.folder, session.name = "Manuals", "Truck"
    (path,) = session.finish()
    assert path == session.library.root / "Manuals" / "Truck"


def test_recovered_scan_waits_for_finish(session: Session, fake: FakeScanner) -> None:
    setup(session, NewDocument.LOAD)
    fake.set(sheets=[[1, 2], [3, 4]], blank=[2])
    blank = load(session).blanks[0]
    session.decide(blank, keep=False)

    later = Session(session.library, session.work, ScanSettings())
    (unsaved,) = later.work.unsaved()
    assert unsaved.document
    assert later.recover(unsaved.document) == 0
    assert later.held and later.settings.new_document is NewDocument.LOAD
    later.name = "Rescued"
    later.finish()  # and it doesn't ask about the blank again
    assert contents(later) == {"Rescued": [1, 3, 4]}
    assert later.work.unsaved() == []


# The command line


def cli(*arguments: str, typed: str = "") -> str:
    result = subprocess.run(
        [sys.executable, "-m", "unstapled.scanner", *arguments],
        input=typed,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_cli_saves_and_asks_about_blanks(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], blank=[2])
    library = tmp_path / "library"
    output = cli("--save", str(library), "--folder", "Receipts", "--each", "load", typed="\ny\nd\n")
    assert "1 pages look blank" in output
    (path,) = (library / "Receipts").iterdir()
    assert [printed_page(page) for page in pdf_pages(path)] == [1]


def test_cli_recovers_after_being_killed(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2], [3, 4]], hang_after=2)
    app = subprocess.Popen(
        [sys.executable, "-m", "unstapled.scanner", "--save", str(tmp_path / "library")],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
    )
    assert app.stdin
    app.stdin.write(b"\n")
    app.stdin.flush()
    deadline = time.monotonic() + 10
    while len({p.stem for p in (tmp_path / "cache").rglob("0*") if p.suffix != ".part"}) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    os.kill(app.pid, signal.SIGKILL)
    app.wait()
    app.stdin.close()

    assert "Saved" in cli("--recover", str(tmp_path / "library"), "--name", "Rescued")
    assert [printed_page(p) for p in pdf_pages(tmp_path / "library" / "Rescued.pdf")] == [3, 4]
    assert "Nothing to recover" in cli("--recover", str(tmp_path / "library"))


def test_cli_measure(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], blank=[2])
    cli("--scan", str(tmp_path / "doc"), typed="\nd\n")
    images = [str(tmp_path / "doc" / name) for name in ("0001.png", "0002.png")]
    first, second = cli("--measure", *images).splitlines()
    assert "looks blank" in first and "something on it" in second
