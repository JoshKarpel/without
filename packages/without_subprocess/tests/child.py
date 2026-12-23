"""
A child process the tests start, which reports what happens to it over a socket.

Run as `child.py PORT BEHAVIOR [ARGUMENT]`.
Each report is a line, `WORD PID`, to the test's server on `PORT`,
and the server reads the connection closing as the process having gone,
which is how a test sees a grandchild die on any platform.
On Windows a virtual environment's `python.exe` is a launcher that runs the interpreter as its child,
so the pid a child reports is not the pid that started it there.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from types import FrameType

# What `Stop()` sends, as Python sees it in the child.
if sys.platform == "win32":
    STOP = signal.SIGBREAK
else:
    STOP = signal.SIGINT


def main() -> None:
    """Connect, act out the behavior, and report."""
    port, behavior, *arguments = sys.argv[1:]
    connection = socket.create_connection(("127.0.0.1", int(port)))

    def report(word: str) -> None:
        connection.sendall(f"{word} {os.getpid()}\n".encode())

    def handled(number: int, frame: FrameType | None) -> None:
        report("handled")
        sys.exit(0)

    def signalled(number: int, frame: FrameType | None) -> None:
        report("signalled")

    match behavior:
        case "handles":
            signal.signal(STOP, handled)
        case "ignores":
            signal.signal(STOP, signal.SIG_IGN)
        case "left behind":
            signal.signal(STOP, signal.SIG_IGN)
            report("left")
            sleep_forever()
        case "lingers":
            signal.signal(STOP, signalled)
        case "parent":
            subprocess.Popen([sys.executable, __file__, port, "left behind"])
            signal.signal(STOP, handled)
        case "stops itself":
            signal.signal(STOP, handled)
            report("ready")
            os.kill(os.getpid(), signal.SIGSTOP)  # type: ignore[attr-defined,unused-ignore]
        case "exits":
            report("ready")
            sys.exit(int(arguments[0]))
        case _:
            raise ValueError(f"unknown behavior {behavior!r}")
    report("ready")
    sleep_forever()


def sleep_forever() -> None:
    """Sleep until a signal ends the process."""
    # Short sleeps rather than one long one: on Windows a sleep wakes only for Ctrl+C,
    # and the Ctrl+Break handler runs between sleeps.
    while True:
        time.sleep(0.05)


main()
