# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import DEVICE, FakeScanner, printed_page
from unstapled.document import Document, ScannedSide
from unstapled.scanner import (
    LoadResult,
    Outcome,
    Scanner,
    ScannerError,
    ScannerInUse,
    ScannerLock,
    find_scanners,
    scan_arguments,
)
from unstapled.settings import Color, ExactSize, Loading, PageSize, ScanSettings, Sides


def wait_until(check: Callable[[], object], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "gave up waiting"
        time.sleep(0.02)


def scan(document: Document, **options: Any) -> LoadResult:  # noqa: ANN401
    load = document.next_load()
    return Scanner(DEVICE).run_load(
        document.settings,
        document.directory,
        lambda side: document.add_side(side, load) and None,
        retry_seconds=0,
        **options,
    )


def reading_order(document: Document) -> list[int]:
    return [printed_page(document.directory / page.file) for page in document.pages]


# Finding it


def test_fast_search_is_enough(fake: FakeScanner) -> None:
    assert find_scanners() == [DEVICE]
    assert len(fake.calls()) == 1


def test_full_search_ignores_webcams_and_junk(fake: FakeScanner) -> None:
    fake.set(found_by="full")
    assert find_scanners() == [DEVICE]
    assert len(fake.calls()) == 2


def test_finds_nothing(fake: FakeScanner) -> None:
    fake.set(found_by="none")
    assert find_scanners() == []


def test_scanimage_not_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ScannerError, match="sane-utils"):
        find_scanners()


# Arguments

AUTO = "--page-height 355 -y 355 --swcrop=yes"


@pytest.mark.parametrize("color", list(Color))
@pytest.mark.parametrize("resolution", [150, 300, 600])
@pytest.mark.parametrize(
    ("sides", "loading", "source"),
    [
        (Sides.BOTH, Loading.FACE_UP, "ADF Duplex"),
        (Sides.BOTH, Loading.FACE_DOWN, "ADF Duplex"),
        (Sides.ONE, Loading.FACE_UP, "ADF Back"),
        (Sides.ONE, Loading.FACE_DOWN, "ADF Front"),
    ],
)
@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ({}, "--page-width 215.9 --page-height 279.4 -x 215.9 -y 279.4"),
        ({"page_size": PageSize.AUTO_CROP}, AUTO),
        (
            {"page_size": PageSize.AUTO_CROP, "longest_sheet": 460},
            f"{AUTO.replace('355', '460')} --buffermode=On --ald=yes",
        ),
        (
            {"page_size": PageSize.AUTO_CROP, "longest_sheet": 860},
            f"{AUTO.replace('355', '860')} --buffermode=On --ald=yes",
        ),
        ({"page_size": PageSize.AUTO_LENGTH}, "--page-height 355 -y 355 --ald=yes"),
        (
            {"page_size": PageSize.AUTO_LENGTH, "longest_sheet": 860},
            "--page-height 860 -y 860 --buffermode=On --ald=yes",
        ),
        (
            {"exact_size": ExactSize(139.7, 215.9)},
            "--page-width 139.7 --page-height 215.9 -x 139.7 -y 215.9",
        ),
        (
            {"exact_size": ExactSize(160.02, 431.8)},
            "--page-width 160.02 --page-height 431.8 -x 160.02 -y 431.8 --buffermode=On",
        ),
        # The longest-sheet choice belongs to auto-crop and mustn't leak in here.
        (
            {"exact_size": ExactSize(100, 355), "longest_sheet": 860},
            "--page-width 100 --page-height 355 -x 100 -y 355",
        ),
    ],
)
def test_arguments(
    color: Color,
    resolution: int,
    sides: Sides,
    loading: Loading,
    source: str,
    size: dict[str, Any],
    expected: str,
) -> None:
    settings = ScanSettings(
        color=color, resolution=resolution, sides=sides, loading=loading, **size
    )
    mode = {"color": "Color", "gray": "Gray", "bw": "Lineart"}[color.value]
    assert scan_arguments(DEVICE, settings, 7) == [
        *("-d", DEVICE, "--source", source, "--mode", mode, "--resolution", str(resolution)),
        *expected.split(),
        *("--format=tiff", "--batch=%04d.tiff", "--batch-start=7"),
    ]


# Order


@pytest.mark.parametrize("loading", list(Loading))
@pytest.mark.parametrize("sides", list(Sides))
def test_two_loads_end_up_in_reading_order(
    fake: FakeScanner, tmp_path: Path, loading: Loading, sides: Sides
) -> None:
    # A % in the folder's name must not reach scanimage's file name pattern.
    document = Document.create(tmp_path / "50%d off", ScanSettings(loading=loading, sides=sides))
    face_up = loading is Loading.FACE_UP
    fake.set(sheets=[[1, 2], [3, 4], [5, 6]], face_up=face_up)
    first = scan(document)
    fake.set(sheets=[[7, 8], [9, 10]], face_up=face_up)
    second = scan(document)

    assert first.outcome is second.outcome is Outcome.DONE
    assert first.messages == second.messages == []
    both = sides is Sides.BOTH
    assert reading_order(document) == list(range(1, 11) if both else range(1, 11, 2))
    # Odd pages are printed on fronts.
    assert [p.side for p in document.pages] == (["front", "back"] * 5 if both else ["front"] * 5)
    assert [p.load for p in document.pages] == ([1] * 6 + [2] * 4 if both else [1] * 3 + [2] * 2)
    assert Document.open(document.directory).pages == document.pages


def test_pages_are_reported_while_the_load_runs(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], hang_after=1)
    arrived = threading.Event()

    def on_side(side: ScannedSide) -> None:
        assert fake.running()
        arrived.set()

    result = Scanner(DEVICE).run_load(ScanSettings(), tmp_path, on_side, arrived.is_set)
    assert result.outcome is Outcome.CANCELLED
    assert len(result.sides) == 1
    assert not fake.running()


def test_never_writes_over_an_image_the_document_forgot(fake: FakeScanner, tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    orphan = document.directory / "0003.png"
    orphan.write_bytes(b"scanned just before a crash")
    fake.set(sheets=[[1, 2]])
    scan(document)
    assert orphan.read_bytes() == b"scanned just before a crash"
    assert sorted(p.file for p in document.pages) == ["0004.tiff", "0005.tiff"]


# Things going wrong


@pytest.mark.parametrize("ignore_terminate", [False, True])
def test_hang_keeps_finished_pages(
    fake: FakeScanner, tmp_path: Path, ignore_terminate: bool
) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    fake.set(sheets=[[1, 2], [3, 4], [5, 6]], hang_after=2, ignore_terminate=ignore_terminate)
    result = scan(document, stall_seconds=1)
    assert result.outcome is Outcome.STALLED
    # The bottom sheet, pages 5 and 6, made it. The hang was on the next one up.
    assert reading_order(document) == [5, 6]
    assert "sheet 2, counting from the bottom" in result.messages[0]
    assert not list(document.directory.glob("*.part"))
    assert not fake.running()


def test_busy_then_works(fake: FakeScanner, tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    fake.set(sheets=[[1, 2]], fail_opens=4)
    assert scan(document).outcome is Outcome.DONE
    assert len(fake.calls()) == 5
    assert reading_order(document) == [1, 2]


def test_busy_gives_up(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], fail_opens=99)
    result = scan(Document.create(tmp_path / "doc", ScanSettings()))
    assert result.outcome is Outcome.BUSY
    assert len(fake.calls()) == 5
    assert "Couldn't open the scanner" in result.messages[0]


def test_empty_feeder(fake: FakeScanner, tmp_path: Path) -> None:
    result = scan(Document.create(tmp_path / "doc", ScanSettings()))
    assert result.outcome is Outcome.EMPTY
    assert len(fake.calls()) == 1


def test_odd_number_of_sides_warns(fake: FakeScanner, tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    fake.set(sheets=[[1, 2], [3, 4]], cut_short_after=3)
    result = scan(document)
    assert result.outcome is Outcome.DONE
    assert "odd number of sides (3)" in result.messages[0]
    assert reading_order(document) == [2, 3, 4]
    assert [p.side for p in document.pages] == ["back", "front", "back"]


def test_one_sided_odd_count_is_normal(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]])
    result = scan(Document.create(tmp_path / "doc", ScanSettings(sides=Sides.ONE)))
    assert result.messages == []


def test_jam_keeps_pages_and_says_so(fake: FakeScanner, tmp_path: Path) -> None:
    document = Document.create(tmp_path / "doc", ScanSettings())
    fake.set(sheets=[[1, 2], [3, 4]], jam_after=2)
    result = scan(document)
    assert reading_order(document) == [3, 4]
    assert "jammed" in result.messages[0]
    assert not list(document.directory.glob("*.part"))


def test_scanner_is_released_if_a_page_cant_be_recorded(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], hang_after=1)

    def full(side: ScannedSide) -> None:
        raise OSError("disk full")

    with pytest.raises(OSError):
        Scanner(DEVICE).run_load(ScanSettings(), tmp_path, full)
    assert not fake.running()
    assert (tmp_path / "0001.tiff").exists()


# The button


def test_reads_the_button(fake: FakeScanner) -> None:
    fake.set(button=[False, True], sheets=[[1, 2]])
    scanner = Scanner(DEVICE)
    first, second = scanner.read_button(), scanner.read_button()
    assert first and (first.pressed, first.paper_loaded) == (False, True)
    assert second and second.pressed


def test_waits_for_the_button(fake: FakeScanner) -> None:
    fake.set(button=[False, False, True])
    assert Scanner(DEVICE).wait_for_button()
    assert len(fake.calls()) == 3


def test_unreachable_is_reported_once_and_so_is_coming_back(fake: FakeScanner) -> None:
    fake.set(button=[True], fail_opens=7)
    reports: list[bool] = []
    assert Scanner(DEVICE).wait_for_button(on_reachable=reports.append)
    assert reports == [False, True]


def test_button_cant_be_read_during_a_load(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], hang_after=1)
    scanner = Scanner(DEVICE)
    stop = threading.Event()
    worker = threading.Thread(
        target=scanner.run_load,
        args=(ScanSettings(), tmp_path),
        kwargs={"should_stop": stop.is_set},
    )
    worker.start()
    try:
        wait_until(fake.calls)
        with pytest.raises(ScannerInUse):
            scanner.read_button()
        assert len(fake.calls()) == 1
    finally:
        stop.set()
        worker.join()


# One user at a time, and nothing left behind


def test_second_copy_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    with ScannerLock(path):
        with pytest.raises(ScannerInUse), ScannerLock(path):
            pass
    with ScannerLock(path):
        pass


def test_child_processes_dont_hold_the_lock(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    with ScannerLock(path):
        child = subprocess.Popen(["sleep", "60"], close_fds=False)
    try:
        with ScannerLock(path):
            pass
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("ignore_terminate", [False, True])
@pytest.mark.parametrize("how", [signal.SIGKILL, signal.SIGTERM, signal.SIGINT])
def test_nothing_survives_the_app(
    fake: FakeScanner, tmp_path: Path, how: signal.Signals, ignore_terminate: bool
) -> None:
    fake.set(sheets=[[1, 2]], hang_after=1, ignore_terminate=ignore_terminate)
    folder = tmp_path / "doc"
    app = subprocess.Popen(
        [sys.executable, "-m", "unstapled.scanner", "--scan", str(folder)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
    )
    assert app.stdin
    app.stdin.write(b"\n")
    app.stdin.flush()
    wait_until(lambda: list(folder.glob("0001.*")))
    wait_until(lambda: len(Document.open(folder).pages) == 1)
    assert fake.running()
    os.kill(app.pid, how)
    app.wait(15)
    app.stdin.close()
    wait_until(lambda: not fake.running())
    assert len(Document.open(folder).pages) == 1


def test_scanimage_dies_if_the_guard_is_killed(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2]], hang_after=1, ignore_terminate=True)
    results: list[LoadResult] = []
    worker = threading.Thread(
        target=lambda: results.append(Scanner(DEVICE).run_load(ScanSettings(), tmp_path))
    )
    worker.start()
    wait_until(lambda: (tmp_path / "0001.tiff").exists())
    (pid,) = fake.running()
    guard = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    os.kill(guard, signal.SIGKILL)
    worker.join(15)
    wait_until(lambda: not fake.running())
    assert len(results[0].sides) == 1


# The command line


def cli(*arguments: str, typed: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "unstapled.scanner", *arguments],
        input=typed,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_cli_list(fake: FakeScanner) -> None:
    assert cli("--list").stdout == DEVICE + "\n"
    fake.set(found_by="none")
    result = cli("--list")
    assert result.returncode == 1
    assert "lid" in result.stderr


def test_cli_scan(fake: FakeScanner, tmp_path: Path) -> None:
    fake.set(sheets=[[1, 2], [3, 4]])
    result = cli("--scan", str(tmp_path / "doc"), "--rotate", "90", typed="\nd\n")
    assert result.returncode == 0, result.stderr
    assert "page 1: 0004.png (front, turn 90 clockwise when saving)" in result.stdout
    assert reading_order(Document.open(tmp_path / "doc")) == [1, 2, 3, 4]


def test_cli_page_size(fake: FakeScanner, tmp_path: Path) -> None:
    for name, options, warning in (
        ("letter", [], "past 11 inches"),
        ("legal", ["--size", "8.5x14"], "past 14 inches"),
        ("auto_length", ["--auto-length"], "past 14 inches"),
        ("auto_crop", ["--auto-crop", "--longest", "460"], "can trim white paper"),
    ):
        fake.set(sheets=[[1, 2]])
        assert warning in cli("--scan", str(tmp_path / name), *options, typed="\nd\n").stdout
        page_size = Document.open(tmp_path / name).settings.page_size
        assert page_size == (name if name.startswith("auto") else "exact")
    assert cli("--scan", str(tmp_path / "bad"), "--longest", "460").returncode == 2


def test_cli_leaves_nothing_after_an_empty_scan(fake: FakeScanner, tmp_path: Path) -> None:
    result = cli("--scan", str(tmp_path / "doc"), typed="\nd\n")
    assert "feeder is empty" in result.stdout
    assert not (tmp_path / "doc").exists()


def test_engine_never_needs_qt() -> None:
    code = (
        "import sys; sys.modules['PySide6'] = None\n"
        "import unstapled.settings, unstapled.document, unstapled.scanner\n"
        "import unstapled.session, unstapled.cli"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
