from __future__ import annotations

import asyncio
import signal
import sys
import threading

import pytest

# uvloop sets a wakeup descriptor of its own, and `restarting` runs on the stdlib event loop only.
STDLIB_LOOP = pytest.mark.asyncio(loop_factories=["asyncio"])

if sys.platform != "win32":  # pragma: posix only  # pragma: no branch
    from without_subprocess.wakeups import woken_by_signals

    def wakeup_descriptor() -> int:
        """The process's wakeup descriptor, or -1 for none, left as it was."""
        descriptor = signal.set_wakeup_fd(-1)
        signal.set_wakeup_fd(descriptor)
        return descriptor

    def signal_this_thread() -> None:
        signal.pthread_kill(threading.get_ident(), signal.SIGUSR1)

    @STDLIB_LOOP
    async def test_a_signal_on_another_thread_wakes_the_loop() -> None:
        loop = asyncio.get_running_loop()
        handled = asyncio.Event()
        before = signal.signal(signal.SIGUSR1, lambda *_: loop.call_soon_threadsafe(handled.set))
        # Late enough to find the loop asleep. If it doesn't, the signal is handled either way,
        # so a slow machine can make this test miss a bug but can't make it fail.
        sender = threading.Timer(0.1, signal_this_thread)
        try:
            with woken_by_signals(loop):
                sender.start()
                async with asyncio.timeout(5):
                    await handled.wait()
        finally:
            sender.join()
            signal.signal(signal.SIGUSR1, before)

    @STDLIB_LOOP
    async def test_the_descriptor_is_set_for_the_block_alone() -> None:
        assert wakeup_descriptor() == -1
        with woken_by_signals(asyncio.get_running_loop()):
            assert wakeup_descriptor() != -1
        assert wakeup_descriptor() == -1

    @STDLIB_LOOP
    async def test_a_descriptor_already_set_stays() -> None:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGUSR1, int)
        try:
            existing = wakeup_descriptor()
            with woken_by_signals(loop):
                assert wakeup_descriptor() == existing
            assert wakeup_descriptor() == existing
        finally:
            loop.remove_signal_handler(signal.SIGUSR1)

    @STDLIB_LOOP
    async def test_a_descriptor_set_during_the_block_outlives_it() -> None:
        loop = asyncio.get_running_loop()
        try:
            with woken_by_signals(loop):
                ours = wakeup_descriptor()
                loop.add_signal_handler(signal.SIGUSR1, int)
                theirs = wakeup_descriptor()
            assert theirs != ours
            assert wakeup_descriptor() == theirs
        finally:
            loop.remove_signal_handler(signal.SIGUSR1)
