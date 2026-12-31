# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""A small command line for trying the engine on a real scanner.

python -m unstapled.scanner --list
python -m unstapled.scanner --scan FOLDER
"""

from __future__ import annotations

import argparse
import logging
import re
import select
import sys
from pathlib import Path

from unstapled.document import FILE_NAME, Document, DocumentError, ScannedSide
from unstapled.scanner import Scanner, ScannerError, ScannerLock, find_scanners
from unstapled.settings import (
    LONGEST_SHEETS,
    MM_PER_INCH,
    RESOLUTIONS,
    ROTATIONS,
    Color,
    ExactSize,
    Loading,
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
    parser.add_argument("--button", action="store_true", help="start loads from its button")
    parser.add_argument("--color", choices=[c.value for c in Color], default=Color.COLOR)
    parser.add_argument("--one-side", action="store_true")
    parser.add_argument("--face-down", action="store_true")
    parser.add_argument("--dpi", type=int, choices=RESOLUTIONS, default=300)
    parser.add_argument("--size", type=_size, metavar="WxL", help="inches, instead of auto-crop")
    parser.add_argument("--longest", type=int, choices=LONGEST_SHEETS, default=355, help="mm")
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
            print(f"  {side.file}: sheet {side.sheet}, {side.side}")

        print("Scanning...")
        result = scanner.run_load(document.settings, document.directory, add)
        for message in result.messages:
            print(message)
        print(f"{len(result.sides)} sides this load, {len(document.pages)} in all.")


def _scan(device: str, args: argparse.Namespace) -> None:
    settings = ScanSettings(
        color=Color(args.color),
        sides=Sides.ONE if args.one_side else Sides.BOTH,
        exact_size=args.size,
        longest_sheet=args.longest,
        resolution=args.dpi,
        loading=Loading.FACE_DOWN if args.face_down else Loading.FACE_UP,
        rotate=args.rotate,
    )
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
    args = _parser().parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR, format="[%(message)s]"
    )
    try:
        with ScannerLock():
            print("Looking for the scanner...", file=sys.stderr)
            devices = find_scanners()
            if not devices:
                raise ScannerError(
                    "No ScanSnap found. Check that its lid is open and USB is connected."
                )
            if args.list:
                print("\n".join(devices))
            else:
                print(f"Using {devices[0]}")
                _scan(devices[0], args)
    except (ScannerError, DocumentError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
