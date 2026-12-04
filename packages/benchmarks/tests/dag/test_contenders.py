from __future__ import annotations

import pytest
from benchmarks.dag.contenders import Shape
from benchmarks.dag.contenders import chain
from benchmarks.dag.contenders import lattice
from benchmarks.dag.contenders import levels
from benchmarks.dag.contenders import no_op
from benchmarks.dag.contenders import prepared
from benchmarks.dag.contenders import sleeper
from benchmarks.dag.contenders import wide

# Every scheduler must compute the same target value on every shape, or a fast one can
# be skipping nodes; checked on graphs small enough to cost nothing.

SHAPES = [chain(5), wide(4), lattice(3, 4)]


@pytest.mark.parametrize("shape", SHAPES, ids=lambda shape: shape.name)
async def test_every_scheduler_computes_the_same_target(shape: Shape) -> None:
    runs = await prepared(shape, no_op)

    assert {await run() for run in runs.values()} == {await runs["without-dag"]()}


def test_a_chain_has_one_node_per_level() -> None:
    assert levels(chain(5)) == (("n0",), ("n1",), ("n2",), ("n3",), ("n4",))


def test_the_critical_path_of_a_chain_is_the_sum_of_its_sleeps() -> None:
    shape = chain(3)
    _step, critical = sleeper(shape, seed=1, low=0.5, high=0.5)

    assert critical == pytest.approx(1.5)


def test_the_critical_path_of_a_wide_graph_is_three_nodes_deep() -> None:
    _step, critical = sleeper(wide(6), seed=1, low=0.25, high=0.25)

    assert critical == pytest.approx(0.75)
