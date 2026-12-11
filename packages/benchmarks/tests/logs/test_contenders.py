from __future__ import annotations

from benchmarks.logs.contenders import MESSAGE
from benchmarks.logs.contenders import agreed_lines

# Every logger must render the same lines (timestamps aside) and nothing for a filtered
# call, or a fast one can be writing less than the others.


async def test_every_logger_renders_the_same_lines() -> None:
    lines = await agreed_lines(3)

    assert [line["order_id"] for line in lines] == [0, 1, 2]
    assert {line["message"] for line in lines} == {MESSAGE}
