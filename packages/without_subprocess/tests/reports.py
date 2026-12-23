"""A server the tests' child processes report to, so a test waits on what a child did rather than on a clock."""

from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

CHILD = Path(__file__).with_name("child.py")

# The return code of a child `spawned` killed after the grace:
# the signal on POSIX, and the exit code `TerminateJobObject` gives on Windows.
if sys.platform == "win32":  # pragma: win32 only
    KILLED = 1
else:  # pragma: posix only
    KILLED = -signal.SIGKILL


@dataclass(frozen=True, slots=True)
class Report:
    """One thing a child process said about itself, or `gone` once its connection closed."""

    word: str
    pid: int


@dataclass(frozen=True, slots=True)
class Reports:
    """The reports from every child started with `command`, in the order they arrived."""

    port: int
    queue: asyncio.Queue[Report]

    def command(self, behavior: str, *arguments: str) -> list[str]:
        """The command that starts a child acting out `behavior` and reporting here."""
        return [sys.executable, str(CHILD), str(self.port), behavior, *arguments]

    async def next(self) -> Report:
        """The next report, or `TimeoutError` if none arrives soon."""
        async with asyncio.timeout(5):
            return await self.queue.get()

    async def expect(self, word: str) -> int:
        """Take the next report, check that it says `word`, and return the reporting pid."""
        report = await self.next()
        assert report.word == word, report
        return report.pid

    async def gone(self, pid: int) -> None:
        """Take reports until `pid`'s connection closes."""
        # How many reports arrive first depends on how the processes interleave.
        while (await self.next()) != Report("gone", pid):  # pragma: no branch
            pass


@asynccontextmanager
async def reporting() -> AsyncIterator[Reports]:
    """A server on a free local port, collecting reports for the duration of the block."""
    queue: asyncio.Queue[Report] = asyncio.Queue()

    async def receive(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Every behavior reports at least once, so the first line names the pid.
        word, number = (await reader.readline()).decode().split()
        pid = int(number)
        queue.put_nowait(Report(word, pid))
        # Windows resets the connection of a process that was killed rather than closing it.
        with suppress(ConnectionResetError):
            async for line in reader:
                queue.put_nowait(Report(line.decode().split()[0], pid))
        queue.put_nowait(Report("gone", pid))
        writer.close()

    server = await asyncio.start_server(receive, "127.0.0.1", 0)
    try:
        yield Reports(server.sockets[0].getsockname()[1], queue)
    finally:
        server.close()
        server.close_clients()
        await server.wait_closed()
