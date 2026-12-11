from __future__ import annotations

import gc
import statistics
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass

# The timing discipline every in-process benchmark here shares, kept in one place so
# the rules are the same wherever a number comes from:
#
# - **The minimum sample, not the mean.** Noise on a machine that is also doing other
#   things is one-sided: it can only make a run slower. The minimum of many batches is
#   therefore the closest estimate of the true cost, and the spread is reported beside
#   it so a run polluted by something else is visible rather than silently averaged in.
# - **The garbage collector stays on.** `timeit` disables it, which is right for
#   comparing unrelated snippets and wrong for code that allocates as it works, where
#   collection is part of what an approach costs. `collect=False` measures the other way.
# - **Agreement before timing.** Contenders that produce different results are not
#   comparable at any speed, so `agreed` fails the run rather than reporting a
#   difference in speed between two different jobs.


@dataclass(frozen=True, slots=True)
class Timing:
    """The distribution of per-call times for one contender, in nanoseconds."""

    samples: tuple[float, ...]

    @property
    def best(self) -> float:
        return min(self.samples)

    @property
    def median(self) -> float:
        return statistics.median(self.samples)

    @property
    def spread(self) -> float:
        """How far the median sits above the best, as a fraction: a noise indicator."""
        return (self.median - self.best) / self.best


@contextmanager
def collector(*, enabled: bool) -> Iterator[None]:
    """Run the block with the garbage collector on or off, restoring its state after."""
    was_enabled = gc.isenabled()
    if enabled:
        gc.enable()
    else:
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()
        else:
            gc.disable()


def measure(call: Callable[[], object], *, number: int, repeat: int, collect: bool = True) -> Timing:
    """Time `call` over `repeat` batches of `number` calls, returning per-call nanoseconds."""
    call()  # warm up: first-call imports, memoized state, template globals
    samples = []
    with collector(enabled=collect):
        for _ in range(repeat):
            start = time.perf_counter_ns()
            for _ in range(number):
                call()
            samples.append((time.perf_counter_ns() - start) / number)
    return Timing(tuple(samples))


async def measure_async(
    call: Callable[[], Awaitable[object]], *, number: int, repeat: int, collect: bool = True
) -> Timing:
    """
    `measure` for a coroutine function, awaited in sequence on the running loop.

    Each call is awaited to completion before the next starts, so what is timed is one
    call's latency including every loop iteration it needs, not a concurrent batch.
    """
    await call()
    samples = []
    with collector(enabled=collect):
        for _ in range(repeat):
            start = time.perf_counter_ns()
            for _ in range(number):
                await call()
            samples.append((time.perf_counter_ns() - start) / number)
    return Timing(tuple(samples))


def agreed[T](what: str, outputs: Mapping[str, T]) -> T:
    """
    The output every contender produced, having proven they all produced the same one.

    A mismatch is a broken benchmark rather than a finding, so it stops the run and
    names the two contenders that disagree.
    """
    reference_name, reference = next(iter(outputs.items()))
    for name, output in outputs.items():
        if output != reference:
            raise SystemExit(
                f"{what}: {name} disagrees with {reference_name}\n  {reference_name}: {reference!r}\n  {name}: {output!r}"
            )
    return reference


def format_duration(nanoseconds: float) -> str:
    """A duration at a readable scale (ns, µs, ms, or s), to three significant figures."""
    # Round before choosing the unit, so 999.6µs reads as 1ms rather than 1e+03µs.
    nanoseconds = float(f"{nanoseconds:.3g}")
    for unit, scale in (("s", 1e9), ("ms", 1e6), ("µs", 1e3)):
        if nanoseconds >= scale:
            return f"{nanoseconds / scale:.3g}{unit}"
    return f"{nanoseconds:.3g}ns"


def print_comparison(timings: Mapping[str, Timing], *, per: int, unit: str, floor: str | None) -> None:
    """
    Print each contender's best time, its cost per `unit`, and its ratio to `floor`.

    `per` is how many `unit`s one timed call covers (requests, events, nodes), so the
    per-unit column compares workloads of different sizes. Rows run fastest first.
    """
    reference = timings[floor].best if floor is not None else None
    width = max(14, len(unit) + 6)
    print(f"  {'contender':<22}{'best':>10}{f'per {unit}':>{width}}{'vs floor':>10}{'spread':>9}")
    for name, timing in sorted(timings.items(), key=lambda item: item[1].best):
        ratio = f"{timing.best / reference:>9.2f}x" if reference is not None else f"{'':>10}"
        print(
            f"  {name:<22}{format_duration(timing.best):>10}{format_duration(timing.best / per):>{width}}"
            f"{ratio}{timing.spread:>8.1%}"
        )
