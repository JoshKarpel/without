from __future__ import annotations

import pytest
from benchmarks.streams.contenders import agreed_total
from benchmarks.streams.contenders import expected
from benchmarks.streams.contenders import fan_out

# Every pipeline must deliver every item through every stage, or a fast result can be a
# pipeline that dropped items; checked here at a size that costs nothing.


@pytest.mark.parametrize("stages", [1, 3])
async def test_every_pipeline_sums_every_item_through_every_stage(stages: int) -> None:
    assert await agreed_total(17, stages, buffer=2) == expected(17, stages)


@pytest.mark.parametrize("buffer", [1, 5])
async def test_every_tee_branch_sees_every_item(buffer: int) -> None:
    assert await fan_out(11, branches=3, buffer=buffer) == (55, 55, 55)
