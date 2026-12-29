"""
Hand a terminal's foreground to a child's process group, and take it back.

A child in a process group of its own is not the terminal's foreground group,
so on POSIX it stops on `SIGTTIN` the moment it reads the terminal,
and the terminal's Ctrl+C reaches the supervisor rather than the child.
`restarting(..., interactive=True)` moves the foreground the way a shell's job control does.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol


class Foreground(Protocol):
    """A terminal whose foreground this process can hand to a child's group and take back."""

    def hand(self, group: int) -> None:
        """Make `group` the terminal's foreground group."""
        ...

    def take_back(self) -> None:
        """Make the group that held the terminal at the start the foreground group again."""
        ...


# What runs here needs a controlling terminal, which a test process does not have,
# so `test_terminal` runs it in a child it gives a pseudo-terminal,
# where the coverage measuring the test process cannot see it.
if sys.platform != "win32":  # pragma: no cover
    import os
    import signal
    from contextlib import suppress
    from dataclasses import dataclass

    from without_subprocess.wakeups import woken_by_signals

    @dataclass(frozen=True, slots=True)
    class Terminal:
        """The controlling terminal on `descriptor`, held by the group `home` until it is handed on."""

        descriptor: int
        home: int

        def hand(self, group: int) -> None:
            """
            Make `group` the foreground group, and continue it in case it stopped before it got there.

            A child that read the terminal before the hand stopped on `SIGTTIN`, hence the `SIGCONT`.
            A child that already exited and was reaped leaves no group to hand to,
            which is `PermissionError` from `tcsetpgrp` and `ProcessLookupError` from `killpg`.
            """
            with suppress(PermissionError, ProcessLookupError):
                os.tcsetpgrp(self.descriptor, group)
                os.killpg(group, signal.SIGCONT)

        def take_back(self) -> None:
            """Make `home` the foreground group again."""
            os.tcsetpgrp(self.descriptor, self.home)

    @contextmanager
    def foreground(interactive: bool) -> Iterator[Foreground | None]:
        """
        The terminal on standard input, when `interactive` and this process's group is its foreground.

        A process outside the foreground group that sets the foreground group is sent `SIGTTOU`,
        which stops it, so it is ignored for as long as the terminal can be handed around.
        A process that does not hold the terminal (started in the background, or with no terminal)
        has nothing to hand, and gets `None`.

        While the terminal can be handed around, a signal always wakes the running loop,
        so a Ctrl+C typed just as this process takes the terminal back isn't left waiting.
        """
        # Descriptor 0 rather than `sys.stdin`: the child inherits the descriptor.
        if not (interactive and os.isatty(0)):
            yield None
            return
        home = os.getpgrp()
        if os.tcgetpgrp(0) != home:
            yield None
            return
        previous = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
        try:
            with woken_by_signals(asyncio.get_running_loop()):
                yield Terminal(0, home)
        finally:
            signal.signal(signal.SIGTTOU, previous)


if sys.platform == "win32":  # pragma: win32 only  # pragma: no branch

    @contextmanager
    def foreground(interactive: bool) -> Iterator[Foreground | None]:
        """
        Nothing: a Windows child in a console process group of its own already reads the console.

        Only Ctrl+C is withheld from it, and Ctrl+Break still reaches it.
        """
        yield None
