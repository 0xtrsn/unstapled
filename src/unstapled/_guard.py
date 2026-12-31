# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs one command, and stops it if the app goes away.

    python _guard.py COMMAND [ARGUMENT ...]

The app holds the other end of this process's standard input. The kernel closes
that pipe however the app ends, even with kill -9, and that is the signal to stop
the command. The app also closes it on purpose to cancel.

Asking the kernel to signal scanimage directly (PR_SET_PDEATHSIG alone) isn't
enough: a gentle signal is ignored when auto-crop hangs, and a harsh one never lets
scanimage tell the scanner to stop feeding. This tries the first, then the second.

It is run by file name, so it must not import the rest of the package.
"""

import ctypes
import os
import select
import signal
import subprocess
import sys

GRACE_SECONDS = 2
PR_SET_PDEATHSIG = 1

_libc = ctypes.CDLL(None)


def _die_with_guard() -> None:
    """If this guard is itself killed, don't leave the command behind."""
    _libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL)


def main() -> int:
    child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, preexec_fn=_die_with_guard)
    exited = os.pidfd_open(child.pid)
    ready, _, _ = select.select([exited, sys.stdin.fileno()], [], [])
    if exited not in ready:
        child.terminate()
        try:
            child.wait(GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            child.kill()
    code = child.wait()
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
