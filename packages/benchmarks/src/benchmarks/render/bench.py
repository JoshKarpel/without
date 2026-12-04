from __future__ import annotations

import argparse
import gc
import importlib.util
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from without_html import render

from benchmarks.hotspots import report
from benchmarks.render.workloads import Workload
from benchmarks.render.workloads import runs
from benchmarks.render.workloads import table_htpy
from benchmarks.render.workloads import table_tree_htpy
from benchmarks.render.workloads import table_tree_without
from benchmarks.render.workloads import table_without
from benchmarks.render.workloads import workloads

# Tachyon, the stdlib sampling profiler (Python 3.15+), run as this interpreter's module.
TACHYON = (sys.executable, "-m", "profiling.sampling")

# An in-process CPU benchmark, which is a different shape from this package's whole-stack
# load benchmarks and so does not reuse their harness. There is no server, no socket, and
# no load generator: the thing under test is a pure function from data to a string, and
# the only honest way to time one is to call it many times in a tight loop and take the
# best result.
#
# Three decisions carry the methodology:
#
# - **Byte-identical output is checked before timing.** Four renderers that disagree about
#   their output are not comparable at any speed, so `compare` fails rather than reports.
# - **The minimum sample, not the mean.** Noise on a machine that is also doing other
#   things is one-sided: it can only make a run slower. The minimum of many repeats is
#   therefore the closest estimate of the true cost, and the spread is reported beside it
#   so a run polluted by something else is visible rather than silently averaged in.
# - **The garbage collector stays on.** `timeit` disables it, which is right for comparing
#   unrelated snippets and wrong here: building a tree allocates thousands of objects, so
#   collection is part of what the approach costs. `--gc-off` measures the other way, and
#   the difference is itself a result.


@dataclass(frozen=True, slots=True)
class Timing:
    """The distribution of per-call times for one renderer, in nanoseconds."""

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


def measure(call: Callable[[], object], *, number: int, repeat: int, collect: bool = True) -> Timing:
    """Time `call` over `repeat` batches of `number` calls, returning per-call nanoseconds."""
    call()  # warm up: first-call imports, memoized tag markup, template globals
    samples = []
    was_enabled = gc.isenabled()
    if not collect:
        gc.disable()
    try:
        for _ in range(repeat):
            start = time.perf_counter_ns()
            for _ in range(number):
                call()
            samples.append((time.perf_counter_ns() - start) / number)
    finally:
        if was_enabled:
            gc.enable()
    return Timing(tuple(samples))


def agreed_output(workload: Workload) -> str:
    """
    The output every renderer produces, having proven they all produce the same one.

    A mismatch is a broken benchmark rather than an interesting finding, so it stops the
    run and shows where the two diverge instead of being reported as a difference in
    speed between two different jobs.
    """
    outputs = {name: render() for name, render in workload.renderers.items()}
    reference_name, reference = next(iter(outputs.items()))
    for name, output in outputs.items():
        if output != reference:
            index = next(
                (i for i, (left, right) in enumerate(zip(reference, output, strict=False)) if left != right),
                min(len(reference), len(output)),
            )
            raise SystemExit(
                f"{workload.name}: {name} disagrees with {reference_name} at byte {index}\n"
                f"  {reference_name}: ...{reference[max(0, index - 40) : index + 40]!r}\n"
                f"  {name}: ...{output[max(0, index - 40) : index + 40]!r}"
            )
    return reference


def compare(workload: Workload, *, number: int, repeat: int, collect: bool) -> None:
    """Time every renderer for one workload and print the comparison."""
    output = agreed_output(workload)
    size = len(output.encode())
    print(f"\n{workload.name}: {workload.description}")
    print(f"  {workload.elements:,} elements, {size:,} bytes of output, identical from every renderer")
    timings = {
        name: measure(render, number=number, repeat=repeat, collect=collect)
        for name, render in workload.renderers.items()
    }
    floor = timings["f-string"].best
    print(f"  {'renderer':<14}{'best':>12}{'ns/element':>12}{'MB/s':>10}{'vs floor':>10}{'spread':>9}")
    for name, timing in sorted(timings.items(), key=lambda item: item[1].best):
        print(
            f"  {name:<14}{timing.best / 1e6:>10.3f}ms{timing.best / workload.elements:>12.0f}"
            f"{size / (timing.best / 1e9) / 1e6:>10.0f}{timing.best / floor:>9.2f}x{timing.spread:>8.1%}"
        )


def phases(*, rows: int, number: int, repeat: int, collect: bool) -> None:
    """
    Split the tree renderers into their build and render halves.

    Only the tree-based contenders have two phases to separate, and the split is the whole
    reason to care: they are different code doing different work, and an optimization that
    helps one does nothing for the other. It is also the half of the design that the other
    two contenders have no equivalent of, since a template and an f-string go from data to
    a string in one pass and leave nothing behind.
    """
    rows_data = runs(rows)
    print(f"\nphases: {rows}-row table, build and render timed separately")
    print(f"  {'renderer':<14}{'build':>12}{'render':>12}{'total':>12}{'build share':>13}")
    for name, build, emit in (
        ("without-html", partial(table_tree_without, rows_data), render),
        ("htpy", partial(table_tree_htpy, rows_data), str),
    ):
        tree = build()
        build_timing = measure(build, number=number, repeat=repeat, collect=collect)
        render_timing = measure(partial(emit, tree), number=number, repeat=repeat, collect=collect)
        total = build_timing.best + render_timing.best
        print(
            f"  {name:<14}{build_timing.best / 1e6:>10.3f}ms{render_timing.best / 1e6:>10.3f}ms"
            f"{total / 1e6:>10.3f}ms{build_timing.best / total:>12.0%}"
        )


def scaling(*, sizes: Sequence[int], number: int, repeat: int, collect: bool) -> None:
    """
    Time the table at several sizes, to show whether cost is linear in elements.

    A per-element figure that holds steady across two orders of magnitude says the cost is
    per-node and there is no hidden quadratic; one that climbs says there is.
    """
    print("\nscaling: the same table at several row counts")
    print(f"  {'rows':>8}{'without-html':>16}{'ns/element':>12}{'htpy':>14}{'ns/element':>12}")
    for size in sizes:
        rows_data = runs(size)
        elements = 2 + 4 + size * 5
        without_timing = measure(partial(table_without, rows_data), number=number, repeat=repeat, collect=collect)
        htpy_timing = measure(partial(table_htpy, rows_data), number=number, repeat=repeat, collect=collect)
        print(
            f"  {size:>8,}{without_timing.best / 1e6:>14.3f}ms{without_timing.best / elements:>12.0f}"
            f"{htpy_timing.best / 1e6:>12.3f}ms{htpy_timing.best / elements:>12.0f}"
        )


def profile(
    workload: Workload,
    renderer: str,
    *,
    sizes: Sequence[str],
    seconds: float,
    sampling_rate: int,
    results: Path,
    top: int,
) -> None:
    """
    Sample one renderer of one workload with Tachyon, and print where its time goes.

    The renderer runs in its own process (`benchmarks.render.loop`) launched *under*
    Tachyon, so the sampler reads it from outside and nothing instruments the calls:
    unlike a deterministic profiler, a function called once per element is not charged
    a per-call overhead, so the proportions are the real ones. `--blocking` freezes the
    process for each read, without which about a sixth of samples fail to read and the
    failures are not spread evenly across frames. The collector is sampled as its own
    `<GC>` frame, so collection shows up as part of what the renderer costs.

    Leaves a binary profile and a flamegraph in `results`, named so that
    `just hotspots` finds them beside the load harness's.
    """
    results.mkdir(parents=True, exist_ok=True)
    out = results / f"render-{workload.name}-{renderer}-prof.tachyon"
    loop = ["-m", "benchmarks.render.loop", workload.name, renderer, "--seconds", str(seconds), *sizes]
    sampled = subprocess.run(
        [*TACHYON, "run", "--blocking", "--sampling-rate", str(sampling_rate), "--binary", "-o", str(out), *loop],
        capture_output=True,
        text=True,
        check=False,
    )
    if sampled.returncode:
        raise SystemExit(f"profiling {workload.name} with {renderer} failed:\n{sampled.stderr}")
    flamegraph = out.with_suffix(".flamegraph.html")
    subprocess.run(
        [*TACHYON, "replay", "--flamegraph", "-o", str(flamegraph), str(out)], check=True, capture_output=True
    )
    print(f"\n{report(out, top)}\n  flamegraph: {flamegraph}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000, help="rows in the table workload")
    parser.add_argument("--cards", type=int, default=200, help="cards in the page workload")
    parser.add_argument("--fragment-rows", type=int, default=20, help="rows in the fragment workload")
    parser.add_argument("--depth", type=int, default=300, help="nesting depth in the deep workload")
    parser.add_argument("--number", type=int, default=20, help="calls per timed batch")
    parser.add_argument("--repeat", type=int, default=9, help="timed batches per renderer")
    parser.add_argument("--gc-off", action="store_true", help="measure with the collector disabled")
    parser.add_argument("--phases", action="store_true", help="split build from render")
    parser.add_argument("--scaling", action="store_true", help="sweep the table size")
    parser.add_argument(
        "--workload",
        action="append",
        help="run only this workload (table, fragment, page, deep); repeat for several (default: all)",
    )
    parser.add_argument(
        "--profile",
        action="append",
        metavar="RENDERER",
        help="sample this renderer on each workload with Tachyon (Python 3.15+); repeat for several",
    )
    parser.add_argument("--profile-seconds", type=float, default=5.0, help="seconds to sample each profiled renderer")
    parser.add_argument("--sampling-rate", type=int, default=10_000, help="Tachyon samples per second")
    parser.add_argument("--top", type=int, default=12, help="packages and frames to show per profile")
    parser.add_argument("--results", type=Path, default=Path(__file__).parent.parent.parent.parent / "results")
    arguments = parser.parse_args()
    if arguments.profile and importlib.util.find_spec("profiling.sampling") is None:
        parser.error("--profile needs Tachyon, which ships with Python 3.15")

    sizes = {
        "rows": arguments.rows,
        "cards": arguments.cards,
        "fragment_rows": arguments.fragment_rows,
        "depth": arguments.depth,
    }
    every = workloads(**sizes)
    unknown = set(arguments.workload or ()) - {workload.name for workload in every}
    if unknown:
        parser.error(f"unknown workload(s): {', '.join(sorted(unknown))}")
    selected = [workload for workload in every if arguments.workload is None or workload.name in arguments.workload]

    collect = not arguments.gc_off
    print(f"garbage collection {'off' if arguments.gc_off else 'on'}, best of {arguments.repeat} batches")
    for workload in selected:
        compare(workload, number=arguments.number, repeat=arguments.repeat, collect=collect)
    if arguments.phases:
        phases(rows=arguments.rows, number=arguments.number, repeat=arguments.repeat, collect=collect)
    if arguments.scaling:
        scaling(sizes=(10, 100, 1_000, 10_000), number=max(1, arguments.number // 4), repeat=5, collect=collect)
    loop_sizes = [f"--{name.replace('_', '-')}={value}" for name, value in sizes.items()]
    if arguments.gc_off:
        loop_sizes.append("--gc-off")
    for renderer in arguments.profile or ():
        for workload in selected:
            if renderer not in workload.renderers:
                print(f"\n{workload.name}: no {renderer} renderer, so nothing to profile")
                continue
            profile(
                workload,
                renderer,
                sizes=loop_sizes,
                seconds=arguments.profile_seconds,
                sampling_rate=arguments.sampling_rate,
                results=arguments.results,
                top=arguments.top,
            )


if __name__ == "__main__":
    main()
