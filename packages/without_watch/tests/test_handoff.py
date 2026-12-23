import asyncio
import threading
from pathlib import Path

import pytest
from without_watch import Rescan
from without_watch import Touched
from without_watch.handoff import Coalescing


async def test_hints_offered_from_another_thread_arrive_with_duplicates_merged() -> None:
    handoff = Coalescing.on_running_loop()
    hints = handoff.stream()
    offering = threading.Thread(
        target=handoff.offer, args=([Touched(Path("/a")), Touched(Path("/a")), Rescan(Path("/b"))],)
    )

    offering.start()
    offering.join()

    assert {await anext(hints), await anext(hints)} == {Touched(Path("/a")), Rescan(Path("/b"))}


async def test_hints_offered_after_a_read_arrive_on_the_next() -> None:
    handoff = Coalescing.on_running_loop()
    hints = handoff.stream()
    handoff.offer([Touched(Path("/first"))])
    assert await anext(hints) == Touched(Path("/first"))

    handoff.offer([Touched(Path("/second"))])

    assert await anext(hints) == Touched(Path("/second"))


async def test_an_empty_offer_wakes_nothing() -> None:
    handoff = Coalescing.on_running_loop()

    handoff.offer([])
    await asyncio.sleep(0)

    assert not handoff.ready.is_set()


async def test_a_failure_ends_the_stream_after_the_hints_offered_before_it() -> None:
    handoff = Coalescing.on_running_loop()
    hints = handoff.stream()
    handoff.offer([Touched(Path("/a"))])
    handoff.fail(OSError("the first failure"))
    handoff.fail(OSError("a later failure"))

    assert await anext(hints) == Touched(Path("/a"))
    with pytest.raises(OSError, match="the first failure"):
        await anext(hints)


def test_offering_after_the_loop_has_closed_does_nothing() -> None:
    handoff = asyncio.run(make())

    handoff.offer([Touched(Path("/late"))])

    assert handoff.pending == set()


async def make() -> Coalescing:
    return Coalescing.on_running_loop()
