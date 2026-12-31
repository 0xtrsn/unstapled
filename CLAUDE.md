# Unstapled

A Linux desktop app for scanning stacks of paper on a Fujitsu ScanSnap iX500: load sheets, press the scanner's button, get correctly ordered pages out as PDF, PNG or JPG. Python and PySide6, GPL-3.0-or-later.

- `docs/SPEC.md`: what to build now, and what is out of scope. Read it before planning any work.
- `legacy/`: the working shell and Tk prototype. It is the reference for scanner behavior. Read it, don't edit it.

## Rules

- **The engine never imports Qt.** Only `src/unstapled/ui/` may import PySide6. The engine must be usable and testable with no display.
- **Never block the UI thread.** Scanner calls take seconds. Run them on a worker thread and report back with Qt signals.
- **Never lose or alter a scan.** Raw page images are never modified. Order and rotation live in `document.json` and are applied when saving. Raw images may be deleted only when the user has "Keep raw images" off, and only after the finished file has been written and checked.
- **Never delete or overwrite a saved document** without a confirmation in the UI.
- **Nothing personal in the repo.** No usernames, hostnames, home paths, scanner serial numbers, network addresses or real scans, including in tests and examples.
- **Don't guess about the hardware.** The "Scanner facts" in the spec cost real debugging. If you think one is wrong, say so and propose a test for the user to run. Never claim something works on the scanner when only the fake one has been tested.

## Conventions

- Git branch is `master`.
- Every source file starts with:
  ```
  # Copyright (C) 2026 0xtrsn
  # SPDX-License-Identifier: GPL-3.0-or-later
  ```
- Type hints throughout. `ruff` for linting and formatting.
- Lengths are millimeters inside the engine. The UI shows inches.
- Ask before adding a dependency, and check that its license is compatible with GPL-3.0-or-later.
- Small commits, one idea each. Work on a branch, never directly on `master`.
- Don't write a README yet.

## Commands

Keep these working, and update this section if they change.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
unstapled            # run the app (from milestone 3, when there is a window)
python -m unstapled.scanner --list         # find the scanner
python -m unstapled.scanner --scan FOLDER  # raw images only; --help for options
python -m unstapled.scanner --save LIBRARY # scan, save and file
pytest               # tests, using the fake scanner
ruff check . && ruff format --check .
```

System packages: `sane-utils` provides `scanimage`.

## Process

- Cloud sessions have no scanner. Use the fake one for tests, and leave hardware checks to the user.
- Explain why a design choice was made, not just what changed.
- Work one milestone at a time. Stop at the end of each with exact steps for trying it on the real scanner.
- Say plainly when something is wrong or uncertain.
