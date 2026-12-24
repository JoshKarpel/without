"""Run a command on each trigger, stopping the run in hand first, and report how each run ended."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import AsyncGenerator
from collections.abc import AsyncIterable
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Sequence
from contextlib import aclosing
from dataclasses import dataclass

from without_async import background_task
from without_async import cancel_futures

from without_subprocess.spawning import Stop
from without_subprocess.spawning import spawned
from without_subprocess.terminal import Foreground
from without_subprocess.terminal import foreground

# What a shell reports for a child that `SIGINT` killed, 128 plus the signal's number.
INTERRUPTED_BY_SHELL = 128 + signal.SIGINT


@dataclass(frozen=True, slots=True)
class Exited:
    """
    How one run of a command ended.

    `returncode` is the command's first process's, negative for a signal on POSIX,
    and `stopped` says whether `restarting` stopped it for a trigger (or for the end of them),
    rather than it ending on its own.
    """

    returncode: int
    stopped: bool

    @property
    def interrupted(self) -> bool:
        """
        Whether the run ended on its own from an interrupt: killed by `SIGINT`, or exiting 130.

        130 is a shell's report of a child `SIGINT` killed,
        so a command run through a shell reads the same as one run directly.
        A child that catches the interrupt and exits cleanly is indistinguishable from any other clean exit.
        """
        return not self.stopped and self.returncode in {-signal.SIGINT, INTERRUPTED_BY_SHELL}


async def restarting(
    command: Sequence[str],
    triggers: AsyncIterable[object],
    *,
    stop: Stop = Stop(),
    interactive: bool = False,
) -> AsyncIterator[Exited]:
    """
    Start `command` on each trigger, stopping the run in hand first, and yield how each run ended.

    Nothing runs before the first trigger,
    so a caller whose triggers don't fire at the start puts one in front of them.
    Each run is `spawned`, so stopping it stops its whole process tree, with `stop`.
    Triggers that arrive while a run is stopping or starting collapse into one restart,
    and a run that ends on its own waits for the next trigger.
    When the triggers end, the run in hand is stopped and the stream ends;
    if they fail, the run is stopped and the failure propagates.
    A command that can't be started raises `NotStarted`, which ends the stream.
    The next run starts when the consumer asks for the next `Exited`,
    so what the consumer does with one finishes before the next run begins.

    ```python
    async for exited in restarting(["just", "test"], watch(Path("packages"))):
        if not exited.stopped:
            print(f"exited with {exited.returncode}; waiting for a change")
    ```

    `interactive` hands each run the terminal, on POSIX when standard input is one
    and this process is in its foreground group:
    a `breakpoint()` in the run prompts, and Ctrl+C reaches the run rather than this process.
    The terminal comes back before each stop and as soon as a run ends,
    so a Ctrl+C between runs reaches this process.
    A run that ends from an interrupt while it holds the terminal (`Exited.interrupted`)
    ends the stream too, since that is what the person pressing Ctrl+C meant.
    On Windows, a run reads the console without it, and it does nothing.
    It runs on the stdlib event loop only, as `spawned` does.
    """
    with foreground(interactive) as terminal:
        async with aclosing(runs(command, triggers, stop, terminal)) as exits:
            async for exited in exits:
                yield exited


async def runs(
    command: Sequence[str],
    triggers: AsyncIterable[object],
    stop: Stop,
    terminal: Foreground | None,
) -> AsyncGenerator[Exited]:
    """`restarting` with the terminal to hand around (`None` for none) passed in rather than found."""
    pending = asyncio.Event()
    async with background_task(pump(triggers, pending)) as pumping:
        while True:
            await until(pending, pumping)
            if pumping.done():
                return
            pending.clear()
            exited = await run(command, stop, terminal, pending, pumping)
            yield exited
            if terminal is not None and exited.interrupted:
                return


async def pump(triggers: AsyncIterable[object], pending: asyncio.Event) -> None:
    """Set `pending` on each trigger, so the triggers that arrive while nobody is waiting collapse into one."""
    async for _ in triggers:
        pending.set()


async def run(
    command: Sequence[str],
    stop: Stop,
    terminal: Foreground | None,
    pending: asyncio.Event,
    pumping: asyncio.Future[None],
) -> Exited:
    """Run `command` until it ends, a trigger arrives, or the triggers end, and stop it."""
    async with spawned(command, stop=stop) as process:
        if terminal is not None:
            terminal.hand(process.pid)
        ending = asyncio.ensure_future(waited(process.wait()))
        try:
            await until(pending, pumping, ending)
            ended = ending.done()
        finally:
            # The terminal comes back before the stop, so a Ctrl+C during the grace reaches this process,
            # and it comes back even when another cancellation arrives during this wait.
            try:
                await cancel_futures([ending])
            finally:
                if terminal is not None:
                    terminal.take_back()
    return Exited(returncode=await process.wait(), stopped=not ended)


async def waited(awaitable: Awaitable[object]) -> None:
    """Await `awaitable` and drop its result, so futures of different results can be waited on together."""
    await awaitable


async def until(event: asyncio.Event, *futures: asyncio.Future[None]) -> None:
    """Wait until `event` is set or any of `futures` is done."""
    waiting = asyncio.ensure_future(waited(event.wait()))
    try:
        await asyncio.wait([waiting, *futures], return_when=asyncio.FIRST_COMPLETED)
    finally:
        await cancel_futures([waiting])
