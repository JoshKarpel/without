"""
The `without-watch` command: `watch` and `restarting` composed, with flags.

One opinion about how those two layers fit, for the one-liner a project reaches for first:
run a command on the tree as it stands, and on each later batch stop its whole process tree and run it again.
A project whose needs outgrow the flags writes its own script from the same two functions,
and `supervise` here is that script with its settings passed in.
This module is the only one in the package that imports `without-cli` and `without-subprocess`,
which the `cli` extra installs.
"""

from __future__ import annotations

import asyncio
import re
import signal
import sys
from collections.abc import AsyncIterator
from collections.abc import Callable
from collections.abc import Coroutine
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from fnmatch import fnmatchcase
from pathlib import Path

from without_cli import PATH
from without_cli import STR
from without_cli import Cardinality
from without_cli import Converter
from without_cli import Streams
from without_cli import argument
from without_cli import command
from without_cli import default
from without_cli import flag
from without_cli import into
from without_cli import many
from without_cli import option
from without_cli import optional
from without_cli import run
from without_subprocess import Stop
from without_subprocess import restarting

from without_watch.changes import Change
from without_watch.gitignore import gitignored
from without_watch.hints import Backend
from without_watch.polling import polling
from without_watch.prunes import CONVENTIONAL
from without_watch.prunes import any_of
from without_watch.prunes import matching
from without_watch.watcher import QUIET
from without_watch.watcher import watch

# What a shell reports for a process `SIGINT` ended, which is what this command ended by.
INTERRUPTED = 130

# What a shell reports for a command it can't find, and for one it finds and can't execute.
NOT_FOUND = 127
NOT_EXECUTABLE = 126

UNITS = {"ms": timedelta(milliseconds=1), "s": timedelta(seconds=1), "m": timedelta(minutes=1)}


def parse_duration(text: str) -> timedelta:
    """`300ms`, `5s`, or `1.5m` as a `timedelta`; a bare number is refused, since its unit would be a guess."""
    parsed = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m)", text)
    if parsed is None:
        raise ValueError(f"expected a duration such as 300ms, 5s, or 2m, got {text!r}")
    return float(parsed[1]) * UNITS[parsed[2]]


DURATION = Converter(metavar="DURATION", parse=parse_duration)

QUIET_TEXT = f"{QUIET // timedelta(milliseconds=1)}ms"


def parse_poll(text: str) -> timedelta:
    """
    A `--poll` interval: a duration above `watch`'s default `quiet`.

    Each tick is a hint, so ticks no further apart than `quiet` never leave the watch quiet,
    and every batch would wait out `max_wait` instead of settling.
    """
    every = parse_duration(text)
    if every <= QUIET:
        raise ValueError(f"expected an interval above {QUIET_TEXT}, the watch's quiet, got {text!r}")
    return every


POLL = Converter(metavar="DURATION", parse=parse_poll)


def at_least_one(words: tuple[str, ...]) -> tuple[str, ...]:
    """The command to run, which has to have a program in it."""
    if not words:
        raise ValueError("expected a command to run, after --")
    return words


COMMAND = Cardinality(at_least_one, repeatable=True, required=True)


@dataclass(frozen=True, slots=True)
class Settings:
    """What the command line asked for."""

    roots: tuple[Path, ...]
    prunes: tuple[str, ...]
    gitignore: bool
    poll: timedelta | None
    selects: tuple[str, ...]
    grace: timedelta
    interactive: bool
    command: tuple[str, ...]

    @classmethod
    def from_flags(
        cls,
        paths: tuple[Path, ...],
        prunes: tuple[str, ...],
        no_gitignore: bool,
        poll: timedelta | None,
        selects: tuple[str, ...],
        grace: timedelta,
        interactive: bool,
        command: tuple[str, ...],
    ) -> Settings:
        """Settings from the flags as parsed, with no `--path` meaning the working directory."""
        return cls(
            roots=paths or (Path(),),
            prunes=prunes,
            gitignore=not no_gitignore,
            poll=poll,
            selects=selects,
            grace=grace,
            interactive=interactive,
            command=command,
        )


SETTINGS = into(
    Settings.from_flags,
    option(
        "--path", many(PATH), summary="A file or directory to watch; repeatable, and the working directory if none."
    ),
    option(
        "--prune",
        many(STR),
        metavar="GLOB",
        summary="Leave out paths whose final component matches this glob; repeatable.",
    ),
    flag("--no-gitignore", summary="Watch what git ignores, too."),
    option(
        "--poll",
        optional(POLL),
        metavar="DURATION",
        summary=f"Rescan on this interval (above {QUIET_TEXT}), for a filesystem that does not notify.",
    ),
    option(
        "--select",
        many(STR),
        metavar="GLOB",
        summary="Restart only for changes whose final component matches this glob; repeatable.",
    ),
    option(
        "--grace",
        default(timedelta(seconds=5), DURATION),
        metavar="DURATION",
        summary="How long a stopped run gets to exit before it is killed; 5s if not given.",
    ),
    flag("--interactive", summary="Hand each run the terminal, so it can read it and Ctrl+C reaches it."),
    argument("command", COMMAND, summary="The command to run, after --."),
)


def selected(batch: frozenset[Change], selects: tuple[str, ...]) -> bool:
    """Whether `batch` holds a change whose final component matches one of `selects`, or `selects` is empty."""
    return not selects or any(fnmatchcase(change.path.name, pattern) for change in batch for pattern in selects)


async def triggers(
    batches: AsyncIterator[frozenset[Change]],
    selects: tuple[str, ...],
) -> AsyncIterator[frozenset[Change]]:
    """
    The first batch whatever it holds, then each later batch `selected` keeps.

    The first is the tree as it stands, which is what starts the first run,
    so it passes even when no file in the tree matches.
    """
    yield await anext(batches)
    async for batch in batches:
        if selected(batch, selects):
            yield batch


if sys.platform == "win32":  # pragma: win32 only

    def failed_to_start(program: str, error: OSError) -> bool:
        """
        Whether `error` is `program` failing to start, rather than the watch failing.

        `CreateProcess` failing gives a Windows error with no filename, and the watch's name a path.
        """
        return error.winerror is not None and error.filename is None

    async def until_signalled(work: Coroutine[object, object, int]) -> int:
        """
        Run `work`: nothing here needs handling on Windows.

        However this process ends, Windows closes its handles,
        and closing a run's Job Object ends every process in it.
        """
        return await work

else:  # pragma: posix only

    def failed_to_start(program: str, error: OSError) -> bool:
        """Whether `error` is `program` failing to start, rather than the watch failing."""
        return error.filename == program

    async def until_signalled(work: Coroutine[object, object, int]) -> int:
        """
        Run `work`, and on `SIGTERM` or `SIGHUP` cancel it, wait for it to stop, and return 128 plus the signal.

        Either signal's default action ends the process with no `finally` run, and the current run,
        in a process group of its own, gets neither the signal nor the stop.
        A second signal cancels again, which skips the rest of the run's grace.
        A signal that already has another disposition keeps it: `nohup` starts a command with `SIGHUP` ignored.
        """
        loop = asyncio.get_running_loop()
        working = asyncio.create_task(work)
        received: list[int] = []

        def end(number: int) -> None:
            received.append(number)
            working.cancel()

        handled = [number for number in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(number) is signal.SIG_DFL]
        for number in handled:
            loop.add_signal_handler(number, end, number)
        try:
            return await working
        except asyncio.CancelledError:
            if not received:
                raise
            return 128 + received[0]
        finally:
            for number in handled:
                loop.remove_signal_handler(number)


async def supervise(settings: Settings, backend: Backend | None, report: Callable[[str], object]) -> int:
    """
    Run the command on the first batch, and again after each selected batch, until the watch ends.

    A run that ends on its own is reported through `report`, and the command waits for a change.
    Returns 130 when the last run ended from an interrupt,
    which with `interactive` is what ends `restarting` (a native watch never ends on its own),
    and 0 otherwise.
    A command that can't be started is reported too, and returns what a shell would:
    127 when there is no such program, and 126 when it can't be executed.
    """
    roots = tuple(root.absolute() for root in settings.roots)
    ignored = (await asyncio.to_thread(gitignored, *roots),) if settings.gitignore else ()
    prune = any_of(CONVENTIONAL, matching(*settings.prunes), *ignored)
    batches = watch(*roots, prune=prune, backend=backend)
    stop = Stop(grace=settings.grace)
    interrupted = False
    program = settings.command[0]
    try:
        async for exited in restarting(
            settings.command, triggers(batches, settings.selects), stop=stop, interactive=settings.interactive
        ):
            interrupted = exited.interrupted
            if not exited.stopped:
                report(f"without-watch: exited with {exited.returncode}; waiting for a change\n")
    except OSError as error:
        if not failed_to_start(program, error):
            raise
        report(f"without-watch: cannot run {program}: {error.strerror}\n")
        return NOT_FOUND if isinstance(error, FileNotFoundError) else NOT_EXECUTABLE
    return INTERRUPTED if interrupted else 0


@command(
    "without-watch",
    SETTINGS,
    summary="Run a command, and stop and rerun it, child processes and all, whenever a watched file changes.",
)
async def app(streams: Streams, settings: Settings) -> int:
    """Choose the backend the flags name, and supervise until the watch or a signal ends it."""
    backend = None if settings.poll is None else polling(settings.poll)
    return await until_signalled(supervise(settings, backend, streams.stderr.write))


def main(argv: Sequence[str] | None = None) -> int:
    """The console script: run the command line, and end on Ctrl+C with 130 rather than a traceback."""
    try:
        return run(app, argv=argv)
    # Tested by a run that sends this process `SIGINT`, which on Windows would terminate it instead.
    except KeyboardInterrupt:  # pragma: posix only
        return INTERRUPTED
