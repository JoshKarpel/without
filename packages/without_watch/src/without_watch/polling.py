# The backend for filesystems that never notify: a Docker bind mount from a macOS or
# Windows host, NFS and SMB shares, WSL's view of Windows drives. Each tick is a
# `Rescan` of every root, and the core's snapshot does the rest.

from __future__ import annotations

from collections.abc import AsyncIterator
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from without_streams import Stream
from without_streams import ticks

from without_watch.hints import Backend
from without_watch.hints import Hint
from without_watch.hints import Rescan


def polling(every: timedelta, *, ticking: Callable[[timedelta], Stream[object]] = ticks) -> Backend:
    """
    A backend that rescans every root on each tick of `ticking(every)`, the first at once.

    Each tick re-walks every root, so `every` has to sit well above the walk's own time,
    and above `watch`'s `quiet`, or the ticks never leave a pause that long and every
    batch waits out `max_wait`.
    Nothing switches to polling on its own, since a quiet filesystem and one that does not
    notify look the same: choose it per mount. The backend ends when the ticks do, which
    the default `ticks` never does.
    """

    async def backend(roots: tuple[Path, ...], desired: Stream[frozenset[Path]]) -> AsyncIterator[Hint]:
        async for _ in ticking(every):
            for root in roots:
                yield Rescan(root)

    return backend
