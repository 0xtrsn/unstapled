# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""A small command line for trying the engine on a real scanner.

python -m unstapled.scanner --list
python -m unstapled.scanner --scan FOLDER      raw images only
python -m unstapled.scanner --save LIBRARY     finished documents, filed
python -m unstapled.scanner --recover LIBRARY  save scans a crash left behind
python -m unstapled.scanner --measure IMAGE... how blank each image looks
"""

from __future__ import annotations

import argparse
import logging
import re
import select
import sys
from pathlib import Path

from unstapled.blank import BLANK_BELOW, marked_share
from unstapled.convert import Converter
from unstapled.document import FILE_NAME, Document, DocumentError, ScannedSide
from unstapled.export import SaveError
from unstapled.library import Library, WorkArea, check_name
from unstapled.scanner import Scanner, ScannerError, ScannerLock, find_scanners
from unstapled.session import BlanksFound, Session
from unstapled.settings import (
    LETTER,
    LONGEST_SHEETS,
    MM_PER_INCH,
    RESOLUTIONS,
    ROTATIONS,
    Color,
    ExactSize,
    Loading,
    NewDocument,
    PageSize,
    PdfQuality,
    SaveAs,
    ScanSettings,
    Sides,
)


def _size(text: str) -> ExactSize:
    match = re.fullmatch(r"\s*(\d*\.?\d+)\s*[xX]\s*(\d*\.?\d+)\s*", text)
    if match is None:
        raise argparse.ArgumentTypeError("should look like 6.3x17, width first, in inches")
    try:
        return ExactSize(float(match[1]) * MM_PER_INCH, float(match[2]) * MM_PER_INCH)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m unstapled.scanner", description=__doc__)
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--list", action="store_true", help="show the scanners found")
    action.add_argument(
        "--scan", metavar="FOLDER", type=Path, help="scan into a new folder, one load or more"
    )
    action.add_argument("--save", metavar="LIBRARY", type=Path, help="scan, save and file")
    action.add_argument("--recover", metavar="LIBRARY", type=Path, help="save unsaved scans")
    action.add_argument("--measure", metavar="IMAGE", type=Path, nargs="+")
    parser.add_argument("--folder", help="folder in the library, such as Receipts")
    parser.add_argument("--name", default="", help="leave out to use the date")
    parser.add_argument("--each", choices=[n.value for n in NewDocument], default="stack")
    parser.add_argument("--save-as", choices=[s.value for s in SaveAs], default="pdf")
    parser.add_argument("--keep-raw", action="store_true")
    parser.add_argument("--quality", choices=[q.value for q in PdfQuality])
    parser.add_argument("--button", action="store_true", help="start loads from its button")
    parser.add_argument("--color", choices=[c.value for c in Color], default=Color.COLOR)
    parser.add_argument("--one-side", action="store_true")
    parser.add_argument("--face-down", action="store_true")
    parser.add_argument("--dpi", type=int, choices=RESOLUTIONS, default=300)
    size = parser.add_mutually_exclusive_group()
    size.add_argument("--size", type=_size, metavar="WxL", default=LETTER, help="default 8.5x11 in")
    size.add_argument("--auto-length", action="store_true", help="sense where the paper ends")
    size.add_argument("--auto-crop", action="store_true", help="may trim white paper too short")
    parser.add_argument(
        "--longest", type=int, choices=LONGEST_SHEETS, help="mm, for the automatic sizes"
    )
    parser.add_argument("--rotate", type=int, choices=ROTATIONS, default=0)
    parser.add_argument("--verbose", action="store_true", help="show scanimage's own output")
    return parser


def _enter_pressed() -> bool:
    if select.select([sys.stdin], [], [], 0)[0]:
        sys.stdin.readline()
        return True
    return False


def _say_reachable(reachable: bool) -> None:
    if reachable:
        print("The scanner is back.")
    else:
        print("Can't reach the scanner. Check that its lid is open and USB is connected.")


def _wait_for_load(scanner: Scanner, button: bool) -> bool:
    """False when the user is finished."""
    if button:
        print("\nLoad sheets and hold the scanner's button. Press Enter here to finish.")
        return scanner.wait_for_button(_enter_pressed, _say_reachable)
    try:
        return input("\nLoad sheets and press Enter, or type d to finish: ").strip() != "d"
    except EOFError:
        return False


def _run_loads(scanner: Scanner, document: Document, button: bool) -> None:
    while _wait_for_load(scanner, button):
        load = document.next_load()

        def add(side: ScannedSide, load: int = load) -> None:
            document.add_side(side, load)
            converter.add(side.file)
            print(f"  {Path(side.file).stem}: sheet {side.sheet}, {side.side}")

        print("Scanning...")
        with Converter(document) as converter:
            result = scanner.run_load(document.settings, document.directory, add)
        for message in result.messages:
            print(message)
        print(f"{len(result.sides)} sides this load, {len(document.pages)} in all.")


def _settings(args: argparse.Namespace) -> ScanSettings:
    page_size = PageSize.EXACT
    if args.auto_length:
        page_size = PageSize.AUTO_LENGTH
    elif args.auto_crop:
        page_size = PageSize.AUTO_CROP
    elif args.longest:
        raise ValueError("--longest is for --auto-length and --auto-crop. Otherwise use --size.")
    return ScanSettings(
        color=Color(args.color),
        sides=Sides.ONE if args.one_side else Sides.BOTH,
        page_size=page_size,
        exact_size=args.size,
        longest_sheet=args.longest or LONGEST_SHEETS[0],
        resolution=args.dpi,
        loading=Loading.FACE_DOWN if args.face_down else Loading.FACE_UP,
        rotate=args.rotate,
        save_as=SaveAs(args.save_as),
        new_document=NewDocument(args.each),
        keep_raw=args.keep_raw,
        pdf_quality=PdfQuality(args.quality) if args.quality else None,
    )


def _warn_about_size(settings: ScanSettings) -> None:
    if settings.page_size is PageSize.EXACT:
        length, option = settings.exact_size.length, "--size"
    else:
        length, option = settings.longest_sheet, "--longest"
    inches = round(length / MM_PER_INCH, 1)
    print(f"Anything past {inches:g} inches long is cut off. Use {option} for longer sheets.")
    if settings.page_size is PageSize.AUTO_CROP:
        print("Auto-crop can trim white paper too short. Check pages before discarding paper.")


def _finish(session: Session) -> None:
    """Save, asking about blanks first."""
    assert session.document is not None
    directory = session.document.directory
    try:
        try:
            saved = session.finish()
        except BlanksFound as found:
            print(f"{len(found.pages)} pages look blank. They are in {directory}")
            for page in found.pages:
                prompt = f"  {page.file} (sheet {page.sheet}, {page.side}). Remove it? [y/N] "
                session.decide(page, keep=input(prompt).strip().lower() != "y")
            saved = session.finish()
    except SaveError as error:
        print(error)
        return
    _say_saved(saved)


def _say_saved(saved: list[Path]) -> None:
    for path in saved:
        print(f"Saved {path}")


def _save(device: str, session: Session, button: bool) -> None:
    scanner = Scanner(device)
    waiting = len(session.work.unsaved())
    if waiting:
        print(f"{waiting} earlier scans were never saved. Use --recover to save them.")
    try:
        while _wait_for_load(scanner, button):
            print("Scanning...")
            report = session.run_load(
                scanner, lambda page, index: print(f"  {Path(page.file).stem}")
            )
            for message in report.result.messages:
                print(message)
            _say_saved(report.saved)
            if report.error:
                print(report.error)
            if report.blanks:
                _finish(session)
            elif session.held:
                print("Not saved yet. Scan more into this document, or finish to save it.")
        if session.document is not None:
            _finish(session)
    except (KeyboardInterrupt, EOFError):
        if session.document is not None:
            print("\nStopped without saving. Use --recover to save these pages.")


def _recover(session: Session) -> None:
    found = session.work.unsaved()
    if not found:
        print("Nothing to recover.")
    for unsaved in found:
        if unsaved.document is None:
            print(f"{unsaved.problem}\nIts images are in {unsaved.directory}")
            continue
        added = session.recover(unsaved.document)
        if added:
            print(f"{added} pages weren't listed yet. Check where they landed.")
        _finish(session)
        session.document = None  # if it couldn't be saved, leave it for next time


def _measure(paths: list[Path], dpi: int) -> None:
    for path in paths:
        share = marked_share(path, dpi)
        verdict = "looks blank" if share < BLANK_BELOW else "has something on it"
        print(f"{path.name}: {share:.4%} marked, {verdict}")


def _scan(device: str, args: argparse.Namespace) -> None:
    settings = _settings(args)
    document = Document.create(args.scan, settings)
    try:
        _run_loads(Scanner(device), document, args.button)
    except KeyboardInterrupt:
        print("\nStopped.")
    if not document.pages:
        (document.directory / FILE_NAME).unlink()
        document.directory.rmdir()
        print("Nothing was scanned.")
        return
    print("\nReading order:")
    for number, page in enumerate(document.pages, start=1):
        turn = f", turn {page.rotation} clockwise when saving" if page.rotation else ""
        print(f"  page {number}: {page.file} ({page.side}{turn})")
    print(f"Images are in {document.directory}")


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    library = args.save or args.recover
    try:
        settings = _settings(args)
        for name in filter(None, (args.folder, args.name)):
            check_name(name)
    except ValueError as error:
        parser.error(str(error))
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR, format="[%(message)s]"
    )
    try:
        if args.measure:
            _measure(args.measure, args.dpi)
            return 0
        if args.scan or args.save:
            _warn_about_size(settings)
        with ScannerLock():
            session = None
            if library:
                session = Session(Library(library), WorkArea(), settings)
                session.folder, session.name = args.folder, args.name
            if args.recover and session:
                _recover(session)
                return 0
            print("Looking for the scanner...", file=sys.stderr)
            devices = find_scanners()
            if not devices:
                raise ScannerError(
                    "No ScanSnap found. Check that its lid is open and USB is connected."
                )
            if args.list:
                print("\n".join(devices))
            elif session:
                _save(devices[0], session, args.button)
            else:
                print(f"Using {devices[0]}")
                _scan(devices[0], args)
    except (ScannerError, DocumentError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
