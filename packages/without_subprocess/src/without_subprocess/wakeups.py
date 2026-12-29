"""
Make sure a signal wakes the event loop.

Python runs a signal's handler on the main thread, between bytecodes,
so a signal that arrives as the main thread goes to sleep in the loop's selector,
or on another thread while it sleeps there, waits for something else to wake the loop.
Under `asyncio.run`, that signal can be the person's Ctrl+C.
`signal.set_wakeup_fd` closes the gap: the signal itself writes to a descriptor the loop is watching.
asyncio sets one only once a handler is added with `loop.add_signal_handler`.
"""

from __future__ import annotations

import asyncio
import signal
import socket
import sys
from collections.abc import Iterator
from contextlib import contextmanager

if sys.platform != "win32":  # pragma: posix only  # pragma: no branch

    @contextmanager
    def woken_by_signals(loop: asyncio.AbstractEventLoop) -> Iterator[None]:
        """
        Wake `loop` for every signal inside the block, unless a wakeup descriptor is already set.

        The descriptor belongs to the whole process, so one that is already set stays,
        and one that is set during the block (as `loop.add_signal_handler` does) is still set after it.
        Anywhere but on the main thread, `signal.set_wakeup_fd` raises `ValueError`.
        """
        # Nothing reads the current descriptor without replacing it.
        previous = signal.set_wakeup_fd(-1)
        if previous != -1:
            signal.set_wakeup_fd(previous)
            yield
            return
        reading, writing = socket.socketpair()
        with reading, writing:
            reading.setblocking(False)
            writing.setblocking(False)
            loop.add_reader(reading, reading.recv, 4096)
            # A full buffer has already woken the loop, so there is nothing to warn about.
            signal.set_wakeup_fd(writing.fileno(), warn_on_full_buffer=False)
            try:
                yield
            finally:
                current = signal.set_wakeup_fd(-1)
                if current != writing.fileno():
                    signal.set_wakeup_fd(current)
                loop.remove_reader(reading)
