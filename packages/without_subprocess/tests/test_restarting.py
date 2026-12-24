from __future__ import annotations

import asyncio
import signal
from collections.abc import AsyncIterator
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta

import pytest
from without_async.testing import yield_once
from without_subprocess import Exited
from without_subprocess import NotStarted
from without_subprocess import Stop
from without_subprocess import restarting
from without_subprocess.restarts import runs
from without_subprocess.terminal import foreground

from packages.without_subprocess.tests.reports import KILLED
from packages.without_subprocess.tests.reports import reporting

# `spawned` asks for `process_group`, which uvloop rejects.
pytestmark = pytest.mark.asyncio(loop_factories=["asyncio"])

END = object()


async def queued(triggers: asyncio.Queue[object]) -> AsyncIterator[object]:
    """Each trigger the test puts, until it puts `END`."""
    while (trigger := await triggers.get()) is not END:
        yield trigger


@dataclass(slots=True)
class RecordingTerminal:
    """A terminal that records what it was asked to do, standing in for one this process does not have."""

    calls: list[tuple[str, int | None]] = field(default_factory=list)

    def hand(self, group: int) -> None:
        self.calls.append(("hand", group))

    def take_back(self) -> None:
        self.calls.append(("take back", None))


@pytest.mark.parametrize(
    ("exited", "interrupted"),
    [
        (Exited(returncode=-signal.SIGINT, stopped=False), True),
        (Exited(returncode=130, stopped=False), True),
        (Exited(returncode=-signal.SIGINT, stopped=True), False),
        (Exited(returncode=1, stopped=False), False),
    ],
)
async def test_a_run_ended_on_its_own_by_sigint_or_a_shells_130_is_interrupted(
    exited: Exited,
    interrupted: bool,
) -> None:
    assert exited.interrupted is interrupted


async def test_without_interactive_there_is_no_terminal_to_hand_around() -> None:
    with foreground(interactive=False) as terminal:
        assert terminal is None


async def test_triggers_that_end_before_any_arrives_run_nothing() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    triggers.put_nowait(END)
    assert [exited async for exited in restarting(["a-command-that-does-not-exist"], queued(triggers))] == []


async def test_a_command_that_cannot_start_ends_the_stream_with_the_failure() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    triggers.put_nowait("a change")
    with pytest.raises(NotStarted, match="a-command-that-does-not-exist"):
        await anext(aiter(restarting(["a-command-that-does-not-exist"], queued(triggers))))


async def test_each_trigger_restarts_the_run_in_hand_and_the_end_of_the_triggers_stops_it() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    async with reporting() as reports:
        exits = restarting(reports.command("handles"), queued(triggers))
        triggers.put_nowait("a change")
        first = asyncio.ensure_future(anext(exits))
        before = await reports.expect("ready")
        triggers.put_nowait("another change")
        assert await first == Exited(returncode=0, stopped=True)
        assert await reports.expect("handled") == before
        assert await reports.expect("gone") == before
        second = asyncio.ensure_future(anext(exits))
        after = await reports.expect("ready")
        triggers.put_nowait(END)
        assert await second == Exited(returncode=0, stopped=True)
        assert [exited async for exited in exits] == []
        assert await reports.expect("handled") == after


async def test_a_run_that_ends_on_its_own_waits_for_the_next_trigger() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    async with reporting() as reports:
        exits = restarting(reports.command("exits", "3"), queued(triggers))
        triggers.put_nowait("a change")
        assert await anext(exits) == Exited(returncode=3, stopped=False)
        following = asyncio.ensure_future(anext(exits))
        # Nothing signals that a run did not start, so this gives one the chance to.
        await asyncio.sleep(0.2)
        assert not following.done()
        triggers.put_nowait("another change")
        assert await following == Exited(returncode=3, stopped=False)
        triggers.put_nowait(END)
        assert [exited async for exited in exits] == []
        first, second = await reports.expect("ready"), await reports.expect("gone")
        assert first == second
        assert reports.queue.get_nowait().word == "ready"


async def test_triggers_that_arrive_during_a_stop_collapse_into_one_restart() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    async with reporting() as reports:
        exits = restarting(reports.command("lingers"), queued(triggers), stop=Stop(grace=timedelta(milliseconds=300)))
        triggers.put_nowait("a change")
        first = asyncio.ensure_future(anext(exits))
        before = await reports.expect("ready")
        triggers.put_nowait("a change that stops the first run")
        assert await reports.expect("signalled") == before
        for change in ("and", "three", "more"):
            triggers.put_nowait(change)
        assert await first == Exited(returncode=KILLED, stopped=True)
        await reports.gone(before)
        second = asyncio.ensure_future(anext(exits))
        after = await reports.expect("ready")
        triggers.put_nowait(END)
        assert await second == Exited(returncode=KILLED, stopped=True)
        assert [exited async for exited in exits] == []
        await reports.gone(after)
        assert reports.queue.empty()


async def test_a_failure_of_the_triggers_stops_the_run_and_propagates() -> None:
    failing = asyncio.Event()

    async def triggers() -> AsyncIterator[object]:
        yield "a change"
        await failing.wait()
        raise ValueError("the watch failed")

    async with reporting() as reports:
        exits = restarting(reports.command("handles"), triggers())
        first = asyncio.ensure_future(anext(exits))
        pid = await reports.expect("ready")
        failing.set()
        assert await first == Exited(returncode=0, stopped=True)
        with pytest.raises(ValueError, match="the watch failed"):
            await anext(exits)
        assert await reports.expect("handled") == pid


async def test_a_run_interrupted_while_it_holds_the_terminal_ends_restarting() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    terminal = RecordingTerminal()
    async with reporting() as reports:
        triggers.put_nowait("a change")
        exits = [exited async for exited in runs(reports.command("exits", "130"), queued(triggers), Stop(), terminal)]
    assert exits == [Exited(returncode=130, stopped=False)]
    assert [call for call, _ in terminal.calls] == ["hand", "take back"]


async def test_a_run_interrupted_without_the_terminal_waits_for_the_next_trigger() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    async with reporting() as reports:
        exits = runs(reports.command("exits", "130"), queued(triggers), Stop(), None)
        triggers.put_nowait("a change")
        assert await anext(exits) == Exited(returncode=130, stopped=False)
        triggers.put_nowait("another change")
        assert await anext(exits) == Exited(returncode=130, stopped=False)
        await exits.aclose()


async def test_the_terminal_is_taken_back_from_a_run_that_is_stopped() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    terminal = RecordingTerminal()
    async with reporting() as reports:
        exits = runs(reports.command("handles"), queued(triggers), Stop(), terminal)
        triggers.put_nowait("a change")
        first = asyncio.ensure_future(anext(exits))
        await reports.expect("ready")
        triggers.put_nowait(END)
        assert await first == Exited(returncode=0, stopped=True)
        assert [exited async for exited in exits] == []
    assert [call for call, _ in terminal.calls] == ["hand", "take back"]


async def test_the_terminal_is_taken_back_however_often_the_consumer_is_cancelled() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    terminal = RecordingTerminal()
    async with reporting() as reports:

        async def consume() -> None:
            async for _ in runs(reports.command("handles"), queued(triggers), Stop(), terminal):
                pass  # pragma: no cover - the run is cancelled before it ends

        triggers.put_nowait("a change")
        consumer = asyncio.create_task(consume())
        await reports.expect("ready")
        while not consumer.done():
            consumer.cancel()  # on every turn, so one lands in each wait of the teardown
            await yield_once()
    assert consumer.cancelled()
    assert [call for call, _ in terminal.calls] == ["hand", "take back"]


async def test_cancelling_the_consumer_stops_the_run_in_hand() -> None:
    triggers: asyncio.Queue[object] = asyncio.Queue()
    async with reporting() as reports:

        async def consume() -> None:
            async for _ in restarting(reports.command("handles"), queued(triggers)):
                pass  # pragma: no cover - the run is cancelled before it ends

        triggers.put_nowait("a change")
        task = asyncio.create_task(consume())
        pid = await reports.expect("ready")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await reports.expect("handled") == pid
        await reports.gone(pid)
