"""
A supervisor the terminal tests start in a session of its own, on a pseudo-terminal they hold.

Run as `interactive.py COMMAND...`.
It makes its standard input its controlling terminal,
runs `restarting(COMMAND, one trigger, interactive=True)`,
prints each `Exited` as `exited RETURNCODE STOPPED`,
and prints `ended` if `restarting` ends.
Once a run has ended, a Ctrl+C lands on a thread other than the event loop's,
which is the case where nothing but `restarting` wakes the loop for it.
"""

from __future__ import annotations

import asyncio
import fcntl
import signal
import sys
import termios
import threading
from collections.abc import AsyncIterator

from without_async import sleep_forever
from without_subprocess import restarting

# The terminal tests are POSIX's alone, and this tells the type checker so.
assert sys.platform != "win32"


async def once() -> AsyncIterator[None]:
    """One trigger, and then none for as long as the supervisor runs."""
    yield None
    await sleep_forever()


def interrupt_another_thread() -> None:
    """Have the kernel deliver this process's `SIGINT` to a thread that isn't the main one."""
    # Started first, since a thread inherits the mask of the one that starts it.
    threading.Thread(target=threading.Event().wait, daemon=True).start()
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})


async def main() -> None:
    """Supervise the command, reporting each run's end."""
    async for exited in restarting(sys.argv[1:], once(), interactive=True):
        interrupt_another_thread()
        print(f"exited {exited.returncode} {exited.stopped}", flush=True)
    print("ended", flush=True)


fcntl.ioctl(0, termios.TIOCSCTTY, 0)
asyncio.run(main())
