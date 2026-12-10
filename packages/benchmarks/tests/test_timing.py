from __future__ import annotations

import gc

import pytest
from benchmarks.timing import Timing
from benchmarks.timing import agreed
from benchmarks.timing import collector
from benchmarks.timing import format_duration
from benchmarks.timing import measure
from benchmarks.timing import measure_async
from benchmarks.timing import print_comparison


def test_measure_reports_one_sample_per_batch() -> None:
    timing = measure(lambda: None, number=2, repeat=3)

    assert len(timing.samples) == 3
    assert timing.best <= timing.median


async def test_measure_async_awaits_every_call_and_reports_one_sample_per_batch() -> None:
    calls = 0

    async def call() -> None:
        nonlocal calls
        calls += 1

    timing = await measure_async(call, number=4, repeat=5)

    assert len(timing.samples) == 5
    assert calls == 1 + 4 * 5  # the warm-up call, then every batch


def test_spread_is_how_far_the_median_sits_above_the_best() -> None:
    assert Timing((100.0, 150.0, 300.0)).spread == pytest.approx(0.5)


def test_the_collector_is_off_inside_the_block_and_restored_after() -> None:
    assert gc.isenabled()
    with collector(enabled=False):
        assert not gc.isenabled()
    assert gc.isenabled()


def test_agreed_returns_the_shared_output() -> None:
    assert agreed("shared", {"a": [1, 2], "b": [1, 2]}) == [1, 2]


def test_agreed_stops_the_run_naming_the_contender_that_disagrees() -> None:
    with pytest.raises(SystemExit, match="b disagrees with a"):
        agreed("broken", {"a": 1, "b": 2})


@pytest.mark.parametrize(
    ("nanoseconds", "expected"),
    [(512.0, "512ns"), (1_500.0, "1.5µs"), (2_340_000.0, "2.34ms"), (999_600.0, "1ms"), (3_000_000_000.0, "3s")],
)
def test_format_duration_picks_a_readable_scale(nanoseconds: float, expected: str) -> None:
    assert format_duration(nanoseconds) == expected


def test_the_collector_stays_off_after_the_block_when_it_was_off_before() -> None:
    gc.disable()
    try:
        with collector(enabled=False):
            pass
        assert not gc.isenabled()
    finally:
        gc.enable()


def test_the_collector_is_on_inside_the_block_when_asked_even_if_it_was_off_before() -> None:
    gc.disable()
    try:
        with collector(enabled=True):
            enabled_inside = gc.isenabled()
        enabled_after = gc.isenabled()
    finally:
        gc.enable()

    assert (enabled_inside, enabled_after) == (True, False)


def test_the_comparison_lists_fastest_first_with_each_ratio_to_the_floor(capsys: pytest.CaptureFixture[str]) -> None:
    print_comparison(
        {"slow": Timing((3_000.0, 3_000.0)), "floor": Timing((1_000.0, 1_100.0, 1_100.0))},
        per=10,
        unit="item",
        floor="floor",
    )

    rows = capsys.readouterr().out.splitlines()
    assert rows[1].split() == ["floor", "1µs", "100ns", "1.00x", "10.0%"]
    assert rows[2].split() == ["slow", "3µs", "300ns", "3.00x", "0.0%"]


def test_a_comparison_without_a_floor_leaves_the_ratio_blank(capsys: pytest.CaptureFixture[str]) -> None:
    print_comparison({"only": Timing((2_000.0,))}, per=1, unit="call", floor=None)

    assert capsys.readouterr().out.splitlines()[1].split() == ["only", "2µs", "2µs", "0.0%"]
