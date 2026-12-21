"""
A supervisor the terminal tests start in a session of its own, on a pseudo-terminal they hold.

Run as `interactive.py COMMAND...`.
It makes its standard input its controlling terminal,
runs `restarting(COMMAND, one trigger, interactive=True)`,
prints each `Exited` as `exited RETURNCODE STOPPED`,
and prints `ended` if `restarting` ends.
"""

from __future__ import annotations

import asyncio
import fcntl
import sys
import termios
from collections.abc import AsyncIterator

from without_async import sleep_forever
from without_subprocess import restarting


async def once() -> AsyncIterator[None]:
    """One trigger, and then none for as long as the supervisor runs."""
    yield None
    await sleep_forever()


async def main() -> None:
    """Supervise the command, reporting each run's end."""
    async for exited in restarting(sys.argv[1:], once(), interactive=True):
        print(f"exited {exited.returncode} {exited.stopped}", flush=True)
    print("ended", flush=True)


# The terminal tests are POSIX's alone, and this tells the type checker so.
assert sys.platform != "win32"
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
asyncio.run(main())
