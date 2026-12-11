from __future__ import annotations

import argparse
import gc
import time

from benchmarks.render.workloads import workloads

# The process `bench --profile` launches under Tachyon: one renderer of one workload,
# called in a loop for a fixed wall time and nothing else, so the profile holds that
# renderer's cost and not the comparison's bookkeeping or the other contenders'.
#
# It rebuilds the workloads from the same sizes rather than receiving a renderer,
# because a renderer is a closure over data built in another process. Rebuilding from
# the sizes reproduces the exact callable the comparison timed, since `workloads` is a
# pure function of them.
#
# Tachyon's `run` samples the whole process, so the import and setup before the loop
# land in the profile too. They are a fraction of a second against the loop's several,
# and they surface under import frames rather than inside any renderer.


def main() -> None:
    parser = argparse.ArgumentParser(description="Render one workload with one renderer in a loop, for a profiler.")
    parser.add_argument("workload")
    parser.add_argument("renderer")
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--cards", type=int, required=True)
    parser.add_argument("--fragment-rows", type=int, required=True)
    parser.add_argument("--depth", type=int, required=True)
    parser.add_argument("--gc-off", action="store_true", help="loop with the collector disabled")
    arguments = parser.parse_args()
    if arguments.gc_off:
        gc.disable()

    by_name = {
        workload.name: workload
        for workload in workloads(
            rows=arguments.rows,
            cards=arguments.cards,
            fragment_rows=arguments.fragment_rows,
            depth=arguments.depth,
        )
    }
    call = by_name[arguments.workload].renderers[arguments.renderer]
    call()  # warm up, as `measure` does, so first-call work is not in the steady state
    deadline = time.monotonic() + arguments.seconds
    while time.monotonic() < deadline:
        call()


if __name__ == "__main__":
    main()
