from __future__ import annotations

import asyncio
import errno
import socket
import sys
from datetime import timedelta

import pytest
from without_subprocess import NotStarted
from without_subprocess import Stop
from without_subprocess import spawned

from packages.without_subprocess.tests.reports import CHILD
from packages.without_subprocess.tests.reports import KILLED
from packages.without_subprocess.tests.reports import reporting

# `spawned` asks for `process_group`, which uvloop rejects.
pytestmark = pytest.mark.asyncio(loop_factories=["asyncio"])


async def test_a_child_that_handles_the_stop_signal_exits_within_the_grace() -> None:
    # On Windows this sends Ctrl+Break to the child's console process group,
    # and the test passing is also the evidence that it did not reach this process.
    async with reporting() as reports:
        async with spawned(reports.command("handles"), stop=Stop(grace=timedelta(seconds=5))) as process:
            pid = await reports.expect("ready")
        assert process.returncode == 0
        assert await reports.expect("handled") == pid


async def test_a_child_that_ignores_the_stop_signal_is_killed_after_the_grace() -> None:
    async with reporting() as reports:
        async with spawned(reports.command("ignores"), stop=Stop(grace=timedelta(milliseconds=200))) as process:
            await reports.expect("ready")
        assert process.returncode == KILLED


async def test_a_grandchild_left_behind_by_its_parent_is_killed_with_the_group() -> None:
    async with reporting() as reports:
        async with spawned(reports.command("parent")) as process:
            first, second = await reports.next(), await reports.next()
        assert {first.word, second.word} == {"ready", "left"}
        assert process.returncode == 0
        await reports.gone(first.pid if first.word == "left" else second.pid)


async def test_a_child_that_already_exited_is_reaped_with_its_own_return_code() -> None:
    async with reporting() as reports:
        async with spawned(reports.command("exits", "3")) as process:
            await process.wait()
        assert process.returncode == 3


async def test_a_cancelled_block_still_stops_the_group() -> None:
    async with reporting() as reports:
        started: asyncio.Future[asyncio.subprocess.Process] = asyncio.get_running_loop().create_future()

        async def hold() -> None:
            async with spawned(reports.command("handles")) as process:
                started.set_result(process)
                await asyncio.Event().wait()

        task = asyncio.create_task(hold())
        process = await started
        await reports.expect("ready")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert process.returncode == 0


async def test_a_cancellation_during_the_start_still_stops_the_child_with_the_signal() -> None:
    # A blocking listener rather than `reporting`: accepting on the loop's own thread holds the start
    # where it is, unfinished, until the child is up and able to handle the signal.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)
        port = listener.getsockname()[1]

        async def hold() -> None:
            async with spawned([sys.executable, str(CHILD), str(port), "handles"]):
                pass  # pragma: no cover - cancelled before the block

        task = asyncio.create_task(hold())
        await asyncio.sleep(0)  # `hold` runs up to the start
        await asyncio.sleep(0)  # the start creates the process
        connection, _ = listener.accept()
        with connection, connection.makefile() as words:
            assert words.readline().startswith("ready ")
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert words.readline().startswith("handled ")


async def test_a_cancellation_as_the_start_fails_propagates() -> None:
    async def hold() -> None:
        async with spawned(["a-command-that-does-not-exist"]):
            pass  # pragma: no cover - never reached

    task = asyncio.create_task(hold())
    await asyncio.sleep(0)  # `hold` runs up to the start
    await asyncio.sleep(0)  # the start fails, and `hold` has yet to hear of it
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_second_cancellation_during_the_stop_skips_the_grace() -> None:
    async with reporting() as reports:
        started: asyncio.Future[asyncio.subprocess.Process] = asyncio.get_running_loop().create_future()

        async def hold() -> None:
            async with spawned(reports.command("lingers"), stop=Stop(grace=timedelta(minutes=5))) as process:
                started.set_result(process)
                await asyncio.Event().wait()

        task = asyncio.create_task(hold())
        process = await started
        await reports.expect("ready")
        task.cancel()
        await reports.expect("signalled")
        task.cancel()
        async with asyncio.timeout(5):
            with pytest.raises(asyncio.CancelledError):
                await task
        assert process.returncode == KILLED


async def test_a_command_that_cannot_start_raises_with_the_program_and_the_reason() -> None:
    with pytest.raises(NotStarted) as raised:
        async with spawned(["a-command-that-does-not-exist", "an-argument"]):
            pass  # pragma: no cover - never reached
    assert raised.value.filename == "a-command-that-does-not-exist"
    assert raised.value.errno == errno.ENOENT
    assert isinstance(raised.value.__cause__, FileNotFoundError)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGSTOP")
async def test_the_stop_continues_a_child_that_stopped_itself() -> None:  # pragma: posix only
    async with reporting() as reports:
        async with spawned(reports.command("stops itself"), stop=Stop(grace=timedelta(seconds=3))) as process:
            await reports.expect("ready")
        assert process.returncode == 0
