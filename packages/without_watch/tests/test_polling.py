from datetime import timedelta
from pathlib import Path

from without_streams import Stream
from without_streams import collect
from without_streams import stream_from_iterable
from without_watch import Rescan
from without_watch import polling

ROOTS = (Path("/first"), Path("/second"))
EVERY = timedelta(seconds=7)


async def test_each_tick_rescans_every_root_until_the_ticks_end() -> None:
    intervals: list[timedelta] = []

    def three_ticks(every: timedelta) -> Stream[object]:
        intervals.append(every)
        return stream_from_iterable(["one", "two", "three"])

    hints = polling(EVERY, ticking=three_ticks)(ROOTS, stream_from_iterable([]))

    assert (await collect(hints), intervals) == ([Rescan(Path("/first")), Rescan(Path("/second"))] * 3, [EVERY])
