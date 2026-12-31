# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import os
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from unstapled import scanner as scanner_module

DEVICE = "fujitsu:ScanSnap iX500:000000"

STATE: dict[str, Any] = {
    "found_by": "any",  # "any", "full" (only the slow search) or "none"
    "sheets": [],  # [front, back] printed page numbers, in reading order
    "face_up": True,  # how the paper was really loaded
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


def printed_page(path: Path) -> int:
    """The page number on the paper in one of the fake scanner's images."""
    data = path.read_bytes()
    start = data.index(b"IDAT")
    (length,) = struct.unpack(">I", data[start - 4 : start])
    return zlib.decompress(data[start + 4 : start + 4 + length])[1]


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeScanner:
    home = tmp_path / "fake"
    home.mkdir()
    fake_bin = Path(__file__).parent / "fake_bin"
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SCANNER", str(home))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("SANE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(scanner_module, "BUTTON_POLL_SECONDS", 0)
    return FakeScanner(home)
