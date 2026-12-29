"""
Start a command in a process group of its own, and stop the whole group on the way out.

A command is a tree: a shell, a task runner, or `uv run` starts children of its own,
and a signal sent to the first process's pid alone leaves them running,
holding whatever they held (a port, a lock, a terminal).
So `spawned` puts the command in a group of its own,
a process group on POSIX and a process group plus a Job Object on Windows,
and stops the group rather than the process.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import AsyncIterator
from collections.abc import Sequence
from contextlib import asynccontextmanager
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta

from without_async import settled
from without_async import timeout

# `SIGINT` lets a Python child run its `finally` blocks and a profiler write its profile.
# Windows has no signals to send to a group, only the console's control events,
# and of those only Ctrl+Break can be sent to a process group of its own.
if sys.platform == "win32":  # pragma: win32 only
    import subprocess

    from without_subprocess.jobs import Job

    DEFAULT_SIGNAL: int = signal.CTRL_BREAK_EVENT
else:  # pragma: posix only
    DEFAULT_SIGNAL: int = signal.SIGINT


@dataclass(frozen=True, slots=True)
class Stop:
    """
    How to stop a process tree: what every process in it is sent, and how long to wait before killing them all.

    The default `signal` is `SIGINT` on POSIX and `CTRL_BREAK_EVENT` on Windows.
    A shell starts its background jobs with `SIGINT` ignored,
    so a command that starts one waits out the whole `grace` on every stop,
    and a caller with such a command passes `Stop(signal=signal.SIGTERM)`.
    """

    signal: int = DEFAULT_SIGNAL
    grace: timedelta = timedelta(seconds=5)


class NotStarted(OSError):
    """
    A command that never ran, with the `errno` and `strerror` of the reason and the program as its `filename`.

    An `errno` of `ENOENT` means there is no such program.
    The type is what tells a command failing to start from any other `OSError`
    raised in the same block, such as one from the triggers of `restarting`.
    """


if sys.platform != "win32":  # pragma: posix only  # pragma: no branch

    @dataclass(frozen=True, slots=True)
    class Group:
        """A child process leading a process group of its own."""

        process: asyncio.subprocess.Process

        @classmethod
        async def start(cls, command: Sequence[str]) -> Group:
            """Start `command` as the leader of a new process group."""
            return cls(await asyncio.create_subprocess_exec(*command, process_group=0))

        def signal(self, number: int) -> None:
            """
            Send `number` to every process in the group, then continue any that are stopped.

            A stopped process holds a signal pending until it continues,
            so without the `SIGCONT` a child that stopped itself
            (or stopped on `SIGTTIN`, reading a terminal it no longer holds)
            would wait out the grace and be killed.
            """
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, number)
                os.killpg(self.process.pid, signal.SIGCONT)

        def kill(self) -> None:
            """
            Kill every process left in the group.

            The group's number is its leader's pid, which the kernel does not reuse
            while any process is still in the group.
            Once the group is empty the number is free:
            usually the kill is a `ProcessLookupError` with nothing left to kill,
            but after the pids wrap it is another group's, and that group is killed.
            Closing that window needs the tree tracked by something other than its number
            (a cgroup per run on Linux, with nothing equivalent on macOS).
            """
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)


if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch

    @dataclass(frozen=True, slots=True)
    class Group:
        """A child process leading a console process group of its own, in a Job Object of its own."""

        process: asyncio.subprocess.Process
        job: Job

        @classmethod
        async def start(cls, command: Sequence[str]) -> Group:
            """
            Start `command` in a new console process group, and assign it to a new job.

            A process the child starts before the assignment is outside the job;
            closing that gap means creating the child suspended,
            which `asyncio.create_subprocess_exec` does not expose.
            """
            job = Job.create()
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                )
            except BaseException:
                job.close()
                raise
            group = cls(process, job)
            try:
                job.assign(process.pid)
            except BaseException:  # pragma: no cover - a fresh child of ours is always ours to assign
                group.kill()
                await process.wait()
                raise
            return group

        def signal(self, number: int) -> None:
            """
            Send `number` to the group.

            A console control event (`CTRL_BREAK_EVENT`) goes to every process in the group;
            anything else is `TerminateProcess` on the leader alone, which `os.kill` does for it.
            Sent to a leader that exited before asyncio set its `returncode`,
            `TerminateProcess` fails, so an `OSError` is ignored as POSIX ignores `ProcessLookupError`:
            the job's close that follows ends whatever is left.
            """
            with suppress(OSError):
                os.kill(self.process.pid, number)

        def kill(self) -> None:
            """End every process in the job."""
            self.job.close()


async def stopped(group: Group, stop: Stop) -> None:
    """
    Stop `group`: signal it, wait for its leader for at most the grace, then kill it, and reap the leader.

    The kill happens whether or not the leader exited within the grace,
    since the leader's exit says nothing about the rest of its group,
    and it happens on cancellation too, which is how a second Ctrl+C skips the grace.
    A leader that has already exited is not signalled:
    nothing would wait for whatever in its group acted on the signal.
    """
    try:
        if group.process.returncode is None:
            group.signal(stop.signal)
            with suppress(TimeoutError):
                async with timeout(stop.grace):
                    await group.process.wait()
    finally:
        group.kill()
        await group.process.wait()


async def stopped_despite_cancellation(group: Group, stop: Stop) -> None:
    """
    Stop `group`, finishing before a cancellation of the caller propagates.

    The cancellation still reaches the stop, where it skips the rest of the grace.
    """
    stopping = asyncio.ensure_future(stopped(group, stop))
    try:
        await asyncio.shield(stopping)
    except asyncio.CancelledError:
        stopping.cancel()
        # The stop's own `CancelledError` is the cancellation being re-raised here,
        # and it does not arrive at all when the stop finished as the cancellation came.
        with suppress(asyncio.CancelledError):
            await settled(stopping)
        raise


@asynccontextmanager
async def spawned(command: Sequence[str], *, stop: Stop = Stop()) -> AsyncIterator[asyncio.subprocess.Process]:
    """
    Run `command` in a process group of its own for the duration of the block, and stop the whole group on exit.

    On exit, by any path, cancellation included, every process in the group is sent `stop.signal`,
    the command's first process gets `stop.grace` to exit,
    and then whatever is left of the group is killed and the first process is reaped,
    so nothing still in the group outlives the block.

    On POSIX, a signal that ends this process without unwinding the block skips all of that
    and leaves the command running: `SIGKILL`, and `SIGTERM` and `SIGHUP` by default.
    A caller that can receive those two cancels its task on them,
    with `loop.add_signal_handler(signal.SIGTERM, task.cancel)`.

    ```python
    async with spawned(["uv", "run", "python", "-m", "server"]) as server:
        await ready()
        ...
    ```

    The stop is shielded: a cancellation of the block waits for it to finish
    before the `CancelledError` propagates,
    and a second cancellation during the stop (a second Ctrl+C) skips the rest of the grace
    and kills the group at once.

    The child inherits this process's standard streams, working directory, and environment.
    On POSIX the group is `process_group=0`, which uvloop's subprocess support rejects,
    so `spawned` runs on the stdlib event loop only.

    A command that can't be started raises `NotStarted`.
    """
    # Settled, because asyncio answers a cancellation during the start by killing the child it has just started:
    # the child gets no stop signal, and the rest of its group is left running.
    starting = asyncio.ensure_future(Group.start(command))
    try:
        group = await settled(starting)
    except OSError as error:
        raise NotStarted(error.errno, error.strerror, command[0]) from error
    except asyncio.CancelledError:
        if starting.exception() is None:
            await stopped_despite_cancellation(starting.result(), stop)
        raise
    try:
        yield group.process
    finally:
        await stopped_despite_cancellation(group, stop)
