# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Find the scanner, read its button, and run loads, all through `scanimage`.

Everything here blocks, so a window must call it from a worker thread.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from types import TracebackType
from typing import IO

from unstapled.document import ScannedSide
from unstapled.settings import Color, Loading, ScanSettings, Sides

log = logging.getLogger(__name__)

SANE_COLOR = {Color.COLOR: "Color", Color.GRAY: "Gray", Color.BLACK_AND_WHITE: "Lineart"}
FUJITSU_CONF = Path("/etc/sane.d/fujitsu.conf")
NORMAL_LENGTH = 355  # longer sheets need extra driver options

OPEN_TRIES = 5
OPEN_RETRY_SECONDS = 2.0
STALL_SECONDS = 60.0
BUTTON_POLL_SECONDS = 0.3
BUTTON_MISSES = 5
WATCH_SECONDS = 0.1

_DEVICE = re.compile(r"^device .(fujitsu:[^']*)'", re.MULTILINE)
_BUTTON = re.compile(r"--scan\[=\(yes\|no\)\] \[(yes|no)\]")
_PAPER = re.compile(r"--page-loaded\[=\(yes\|no\)\] \[(yes|no)\]")
_OPEN_FAILED = re.compile(r"^scanimage: open of device .* failed", re.MULTILINE)
_IMAGE = re.compile(r"(\d+)\.png")


class ScannerError(Exception):
    """Something the user has to deal with. The message says what to do."""


class ScannerInUse(ScannerError):
    """Something else has the scanner."""


class _Process:
    """A `scanimage` that can't outlive this app. See _guard.py."""

    def __init__(
        self,
        arguments: list[str],
        output: IO[bytes],
        directory: Path | None = None,
        config: str | None = None,
    ) -> None:
        program = shutil.which("scanimage")
        if program is None:
            raise ScannerError("scanimage isn't installed. Install the sane-utils package.")
        # Messages are matched as text, so ask for them untranslated.
        environment = {**os.environ, "LC_ALL": "C"}
        environment.pop("LANGUAGE", None)
        if config is not None:
            environment["SANE_CONFIG_DIR"] = config
        guard = Path(__file__).with_name("_guard.py")
        log.info("scanimage %s", " ".join(arguments))
        self._popen = subprocess.Popen(
            [sys.executable, "-I", "-S", str(guard), os.path.abspath(program), *arguments],
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.STDOUT,
            cwd=directory,
            env=environment,
            # Ctrl+C in a terminal goes to every process in the group. The app
            # should be the one to decide when scanimage stops.
            start_new_session=True,
        )

    def running(self) -> bool:
        return self._popen.poll() is None

    def wait(self, seconds: float) -> bool:
        """Wait for it to end. False if it is still going."""
        try:
            self._popen.wait(seconds)
        except subprocess.TimeoutExpired:
            return False
        return True

    def stop(self) -> None:
        """Stop it if it is still running, and don't return until it is gone."""
        assert self._popen.stdin is not None
        self._popen.stdin.close()
        if not self.wait(10):
            self._popen.kill()
            self._popen.wait()


def _read(output: IO[bytes]) -> str:
    output.seek(0)
    # A network printer's status page can be in any encoding.
    return output.read().decode("utf-8", errors="replace")


def _ask(arguments: list[str], seconds: float, config: str | None = None) -> str:
    """Run a short command and return what it printed.

    Exit status is ignored: scanimage can fail after printing what was needed.
    """
    with tempfile.TemporaryFile() as output:
        process = _Process(arguments, output, config=config)
        try:
            if not process.wait(seconds):
                log.warning("scanimage gave no answer in %g seconds", seconds)
        finally:
            process.stop()
        return _read(output)


def find_scanners() -> list[str]:
    """SANE names of the Fujitsu scanners, such as `fujitsu:ScanSnap iX500:...`."""
    # Fast try: a private config that loads only the Fujitsu driver, so there is
    # no wait for webcams and network printers.
    with tempfile.TemporaryDirectory(prefix="unstapled-") as config:
        Path(config, "dll.conf").write_text("fujitsu\n")
        if FUJITSU_CONF.is_file():
            shutil.copy(FUJITSU_CONF, config)
        found = _DEVICE.findall(_ask(["-L"], 30, config))
    # Slow try: every driver.
    return found or _DEVICE.findall(_ask(["-L"], 90))


def _mm(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def scan_arguments(device: str, settings: ScanSettings, first_number: int) -> list[str]:
    """Arguments for one load. Images are written to the current folder."""
    if settings.sides is Sides.BOTH:
        source = "ADF Duplex"
    elif settings.loading is Loading.FACE_UP:
        source = "ADF Back"  # a face-up sheet has its printed side toward the back sensor
    else:
        source = "ADF Front"
    arguments = ["-d", device, "--source", source]
    arguments += ["--mode", SANE_COLOR[settings.color], "--resolution", str(settings.resolution)]

    if settings.exact_size is not None:
        width, length = _mm(settings.exact_size.width), _mm(settings.exact_size.length)
        arguments += ["--page-width", width, "--page-height", length, "-x", width, "-y", length]
        long_sheet = settings.exact_size.length > NORMAL_LENGTH
    else:
        length = str(settings.longest_sheet)
        arguments += ["--page-height", length, "-y", length, "--swcrop=yes"]
        long_sheet = settings.longest_sheet > NORMAL_LENGTH
    if long_sheet:
        arguments.append("--buffermode=On")  # hold the page in the scanner's memory
        if settings.exact_size is None:
            arguments.append("--ald=yes")  # stop at the end of the paper

    # The name is relative because scanimage treats it as a printf pattern: a % in
    # the folder's own path would be misread.
    return [*arguments, "--format=png", "--batch=%04d.png", f"--batch-start={first_number}"]


@dataclass(frozen=True)
class ButtonState:
    pressed: bool
    paper_loaded: bool | None  # None if the scanner didn't say


class Outcome(Enum):
    DONE = auto()  # the feeder ran out
    EMPTY = auto()  # there was no paper to start with
    STALLED = auto()  # stopped because no new side arrived
    CANCELLED = auto()
    BUSY = auto()  # the scanner never opened
    FAILED = auto()


@dataclass
class LoadResult:
    outcome: Outcome
    sides: list[ScannedSide]
    messages: list[str] = field(default_factory=list)  # for the user


def _never() -> bool:
    return False


class Scanner:
    """One scanner. Only one thing uses it at a time, even across threads."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._in_use = threading.Lock()

    def read_button(self) -> ButtonState | None:
        """Read the button once. None if the scanner can't be reached."""
        if not self._in_use.acquire(blocking=False):
            raise ScannerInUse("The button can't be read during a load.")
        try:
            text = _ask(["-d", self.device, "-A"], 15)
        finally:
            self._in_use.release()
        button = _BUTTON.search(text)
        if button is None:
            log.warning("Couldn't read the button: %s", text.strip()[:500])
            return None
        paper = _PAPER.search(text)
        return ButtonState(button[1] == "yes", paper[1] == "yes" if paper else None)

    def wait_for_button(
        self,
        should_stop: Callable[[], bool] = _never,
        on_reachable: Callable[[bool], None] = lambda reachable: None,
    ) -> bool:
        """Wait for a press. False if `should_stop` ended the wait.

        `on_reachable(False)` is called once after several failed reads in a row, and
        `on_reachable(True)` if the scanner comes back.
        """
        misses = 0
        while not should_stop():
            state = self.read_button()
            if state is None:
                misses += 1
                if misses == BUTTON_MISSES:
                    on_reachable(False)
            else:
                if misses >= BUTTON_MISSES:
                    on_reachable(True)
                misses = 0
                if state.pressed:
                    return True
            time.sleep(BUTTON_POLL_SECONDS)
        return False

    def run_load(
        self,
        settings: ScanSettings,
        directory: Path,
        on_side: Callable[[ScannedSide], None] = lambda side: None,
        should_stop: Callable[[], bool] = _never,
        stall_seconds: float = STALL_SECONDS,
        retry_seconds: float = OPEN_RETRY_SECONDS,
    ) -> LoadResult:
        """Scan until the feeder is empty, calling `on_side` as each image is finished."""
        with self._in_use:
            for attempt in range(1, OPEN_TRIES + 1):
                load = _Load(self.device, settings, directory, on_side)
                result = load.run(should_stop, stall_seconds)
                if result.outcome is not Outcome.BUSY or attempt == OPEN_TRIES:
                    return result
                log.info("The scanner is busy (try %d of %d)", attempt, OPEN_TRIES)
                retry_at = time.monotonic() + retry_seconds
                while time.monotonic() < retry_at:
                    if should_stop():
                        return LoadResult(Outcome.CANCELLED, [])
                    time.sleep(min(WATCH_SECONDS, retry_seconds))
            raise AssertionError("unreachable")


class _Load:
    """One run of `scanimage`."""

    def __init__(
        self,
        device: str,
        settings: ScanSettings,
        directory: Path,
        on_side: Callable[[ScannedSide], None],
    ) -> None:
        self.device = device
        self.settings = settings
        self.directory = directory
        self.on_side = on_side
        self.sides: list[ScannedSide] = []
        # Count from the images on disk, not the document's pages: scanimage
        # overwrites, and an image must survive even if nothing lists it.
        self.last_number = max((number for number, _ in self._images()), default=0)

    def _images(self) -> list[tuple[int, str]]:
        """Finished images. Those still being written end in .part and don't match."""
        names = (path.name for path in self.directory.iterdir())
        return sorted((int(m[1]), m[0]) for name in names if (m := _IMAGE.fullmatch(name)))

    def _collect(self) -> bool:
        """Report images that have appeared since last time. True if there were any."""
        new = [(number, name) for number, name in self._images() if number > self.last_number]
        per_sheet = 2 if self.settings.sides is Sides.BOTH else 1
        for number, name in new:
            arrival = len(self.sides)
            side = ScannedSide(name, arrival // per_sheet + 1, self.settings.side_at(arrival))
            self.last_number = number
            self.sides.append(side)
            self.on_side(side)
        return bool(new)

    def run(self, should_stop: Callable[[], bool], stall_seconds: float) -> LoadResult:
        stopped: Outcome | None = None
        with tempfile.TemporaryFile() as output:
            arguments = scan_arguments(self.device, self.settings, self.last_number + 1)
            process = _Process(arguments, output, directory=self.directory)
            try:
                last_arrival = time.monotonic()
                while process.running():
                    if self._collect():
                        last_arrival = time.monotonic()
                    if should_stop():
                        stopped = Outcome.CANCELLED
                        break
                    if time.monotonic() - last_arrival >= stall_seconds:
                        stopped = Outcome.STALLED
                        break
                    time.sleep(WATCH_SECONDS)
            finally:
                # Also reached if on_side fails, or on Ctrl+C.
                process.stop()
                for part in self.directory.glob("*.part"):
                    part.unlink(missing_ok=True)
            self._collect()
            text = _read(output)
        log.info("scanimage said:\n%s", text.strip())
        return self._judge(stopped, text)

    def _judge(self, stopped: Outcome | None, text: str) -> LoadResult:
        """Decide how it went from the images that arrived, not from the exit status."""
        both = self.settings.sides is Sides.BOTH
        messages = []
        # Rounding notices and the feeder running out are normal.
        problems = [
            line.removeprefix("scanimage: ")
            for line in text.splitlines()
            if line.startswith("scanimage: ")
            and "rounded value" not in line
            and "out of documents" not in line
        ]

        if stopped is Outcome.CANCELLED:
            outcome = Outcome.CANCELLED
        elif stopped is Outcome.STALLED:
            outcome = Outcome.STALLED
            sheet = len(self.sides) // (2 if both else 1) + 1
            messages.append(
                "The scanner stopped sending pages, so this load was ended. Finished pages "
                f"were kept. Check sheet {sheet}, counting from the bottom of the stack as loaded."
            )
        elif self.sides:
            outcome = Outcome.DONE
            if problems:
                messages.append(
                    f"The scanner reported a problem ({problems[-1]}), so some sheets may be "
                    "missing. Finished pages were kept."
                )
        elif _OPEN_FAILED.search(text):
            outcome = Outcome.BUSY
            messages.append(
                "Couldn't open the scanner. Close any other program using it. If that doesn't "
                "help, close its lid, wait 5 seconds, open it, and scan again."
            )
        elif "out of documents" in text:
            outcome = Outcome.EMPTY
            messages.append("The feeder is empty. Load some sheets and scan again.")
        else:
            outcome = Outcome.FAILED
            reason = problems[-1] if problems else "scanimage gave no reason"
            messages.append(f"Nothing was scanned: {reason}.")

        if both and len(self.sides) % 2:
            messages.append(
                f"This load has an odd number of sides ({len(self.sides)}), so a sheet was "
                "probably cut short. Check the last sheet that went through."
            )
        return LoadResult(outcome, self.sides, messages)


class ScannerLock:
    """Keeps a second Unstapled off the scanner while a document is open.

    The kernel drops the lock when this process ends, so a crash can't leave it
    stuck. Python doesn't pass the file to child processes, so they can't hold it.
    """

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            folder = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("XDG_CACHE_HOME")
            path = Path(folder or Path.home() / ".cache") / "unstapled.lock"
        self.path = path
        self._file: IO[bytes] | None = None

    def __enter__(self) -> ScannerLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = self.path.open("ab")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            file.close()
            raise ScannerInUse(
                "Another copy of Unstapled is using the scanner. Close it first."
            ) from None
        self._file = file
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


if __name__ == "__main__":
    from unstapled.cli import main

    sys.exit(main())
