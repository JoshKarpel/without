from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pytest
from without_http.idle import IdleLimit


@dataclass(slots=True)
class _Clock:
    now: float

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("monotonic_elapsed", "wall_elapsed", "exceeded"),
    [
        pytest.param(20.0, 20.0, False, id="at the limit"),
        pytest.param(20.5, 3.0, True, id="past it by the monotonic clock alone"),
        pytest.param(3.0, 20.5, True, id="past it by the wall clock alone, as after a suspend"),
        pytest.param(20.5, -3600.0, True, id="past it with the wall clock set back"),
        pytest.param(3.0, -3600.0, False, id="within it with the wall clock set back"),
    ],
)
def test_the_longer_of_the_two_ages_decides(monotonic_elapsed: float, wall_elapsed: float, exceeded: bool) -> None:
    monotonic, wall = _Clock(500.0), _Clock(1_800_000_000.0)
    quiet = IdleLimit(timedelta(seconds=20), monotonic=monotonic, wall=wall).start()

    monotonic.now += monotonic_elapsed
    wall.now += wall_elapsed

    assert quiet.exceeded is exceeded


def test_the_time_elapsed_leaves_out_what_only_the_wall_clock_saw() -> None:
    monotonic, wall = _Clock(500.0), _Clock(1_800_000_000.0)
    quiet = IdleLimit(None, monotonic=monotonic, wall=wall).start()

    monotonic.now += 3.0
    wall.now += 600.0

    assert quiet.elapsed == timedelta(seconds=3)
