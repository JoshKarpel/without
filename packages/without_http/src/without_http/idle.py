"""
How long a pooled connection has been quiet, for a process that may itself have been stopped.

The clock arithmetic alone, so the pool can decide what an expired connection means
and this can be tested without one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True, slots=True)
class IdleLimit:
    """
    How long a connection may be quiet before it is no longer trusted, and the clocks to tell by.

    It takes two clocks because neither is enough.
    When a virtual machine is suspended to a snapshot,
    `monotonic` resumes from where it stopped, so it hides the whole gap
    (as `CLOCK_BOOTTIME` does too, since the guest never saw a suspend).
    `wall` is corrected to include the gap, but only some time after the machine resumes,
    and it can also be set backwards.
    """

    bound: timedelta
    monotonic: Callable[[], float]
    wall: Callable[[], float]

    def start(self) -> Quiet:
        """Begin a quiet period now, for a connection that has just shown it is alive."""
        return Quiet(limit=self, monotonic=self.monotonic(), wall=self.wall())


@dataclass(frozen=True, slots=True)
class Quiet:
    """A period in which nothing has been heard from a connection's peer."""

    limit: IdleLimit
    monotonic: float
    wall: float

    @property
    def exceeded(self) -> bool:
        """
        Whether this has outlasted its limit by either clock.

        The larger of the two ages decides, so a clock that is wrong can only retire
        a connection early, which costs one new connection.
        """
        age = max(self.limit.monotonic() - self.monotonic, self.limit.wall() - self.wall)
        return timedelta(seconds=age) > self.limit.bound
