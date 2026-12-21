# How a backend whose platform calls it back on a thread of its own (an FSEvents dispatch
# queue, a thread blocked in `ReadDirectoryChangesW`) hands its hints to the event loop.
#
# A hint says where to look, not what happened, so two of the same hint waiting together
# are one: the handoff holds a set, and a consumer that stops reading holds at most one
# hint per distinct path changed meanwhile, however many events the platform delivers.

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from collections.abc import Callable
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from dataclasses import field

from without_watch.hints import Hint


@dataclass(slots=True)
class Coalescing:
    """
    Hints offered from any thread, read on the loop as one stream, duplicates merged.

    `offer` and `fail` are safe to call from any thread, and after the loop has closed,
    when they do nothing. The stream raises the first failure once every hint offered
    before it has been read.
    """

    loop: asyncio.AbstractEventLoop
    pending: set[Hint] = field(default_factory=set)
    failure: BaseException | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)

    @classmethod
    def on_running_loop(cls) -> Coalescing:
        return cls(loop=asyncio.get_running_loop())

    def offer(self, hints: Iterable[Hint]) -> None:
        """Add `hints` to what the stream yields next."""
        self.call(self.add, tuple(hints))

    def fail(self, error: BaseException) -> None:
        """End the stream with `error`, after the hints already offered."""
        self.call(self.record, error)

    def call[T](self, function: Callable[[T], None], argument: T) -> None:
        # A closed loop means the stream's reader is gone, which is the ordinary end of a
        # watch whose platform delivered one more batch on its way down.
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(function, argument)

    def add(self, hints: tuple[Hint, ...]) -> None:
        if hints:
            self.pending.update(hints)
            self.ready.set()

    def record(self, error: BaseException) -> None:
        if self.failure is None:
            self.failure = error
        self.ready.set()

    async def stream(self) -> AsyncIterator[Hint]:
        while True:
            await self.ready.wait()
            self.ready.clear()
            taken, self.pending = self.pending, set()
            for hint in taken:
                yield hint
            if self.failure is not None and not self.pending:
                raise self.failure
