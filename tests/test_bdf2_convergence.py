"""Offline checks of internal steps and temporal refinement diagnostics."""

import math

import numpy as np
import pytest

from hydro_disturb_bench.bdf2_convergence import observed_orders, verify_time_grid


def test_four_runs_with_quadratic_error():
    exact = np.array([10, 0, -3])
    direction = np.array([3, -4, 0])
    runs = [exact + dt**2 * direction for dt in (1, 0.5, 0.25, 0.125)]
    result = observed_orders(runs)
    assert len(result) == 2
    for i, row in enumerate(result):
        assert row == pytest.approx(
            {
                "order": 2,
                "cosine": 1,
                "coarse_l2": 3.75 / 4**i,
                "fine_l2": 3.75 / 4 ** (i + 1),
            }
        )


def test_difference_direction_and_growth_are_retained():
    first, second = observed_orders([[1, 0], [0, 0], [2, 0], [2, 1]])
    assert first["order"] == -1
    assert first["cosine"] == -1
    assert second["cosine"] == 0


def test_small_differences_do_not_underflow_when_squared():
    row = observed_orders([[5e-200], [1e-200], [0]])[0]
    assert row["order"] == pytest.approx(2.0)
    assert row["cosine"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    "series",
    [
        [],
        [[0], [1]],
        [[], [], []],
        [[0, 1], [1], [2]],
        [0, 1, 2],
        [[[0]], [[1]], [[2]]],
        [[0], [0], [1]],
        [[0], [1], [1]],
        [[1e308], [-1e308], [0]],
        [[0], [math.nan], [1]],
        [[0], [1], [math.inf]],
        [[0], [1], [2 + 0j]],
        [[0], [1], ["2"]],
        [[0], [True], [2]],
    ],
)
def test_invalid_or_indeterminate_series(series):
    with pytest.raises(ValueError):
        observed_orders(series)


def test_internal_times_and_maximum_step_error():
    assert verify_time_grid(np.arange(5) * 0.25, 0.25, 1, atol=0) == 0.0
    t = [0, 0.25, 0.5 + 2**-45, 0.75, 1.0]
    assert verify_time_grid(t, 0.25, 1) == 2**-45


def test_single_roundoff_step_after_1280_steps():
    dt = 31.25e-6
    times = [0.0]
    for _ in range(1280):
        times.append(times[-1] + dt)
    assert times[-1] < 0.04
    err = verify_time_grid(times, dt, 0.04)
    assert 0 < err < 4e-18
    assert verify_time_grid([*times, 0.04], dt, 0.04) == err


@pytest.mark.parametrize(
    "times",
    [
        [],
        [1],
        [0, 0.25, 0.5, 0.75],
        [0, 0.25, 0.75, 1],
        [0, 0.25, 0.5, 0.5, 1],
        [0, 0.25, 0.75, 0.5, 1],
        [0, 0.25, 0.5, 0.75, 1, 1],
        [0, 0.25, 0.5, 0.75, 1 - 5e-14, 1 - 3e-14, 1],
        [0, 0.25, 0.5, 0.75, 1 - 5e-10, 1],
        [0, 0.25 + 5e-10, 0.5 + 5e-10, 0.75 + 5e-10, 1],
        [5e-10, 0.25, 0.5, 0.75, 1],
        [0, 0.25 + 8e-14, 0.5 - 8e-14, 0.75, 1],
        [0, 0.25, math.nan, 0.75, 1],
        [0, "0.25", 0.5, 0.75, 1],
        [[0], [0.25], [0.5], [0.75], [1]],
    ],
)
def test_reject_shifted_malformed_or_irregular_times(times):
    with pytest.raises(ValueError):
        verify_time_grid(times, 0.25, 1)


@pytest.mark.parametrize(
    ("dt", "end", "atol"),
    [(0, 1, 0), (-1, 1, 0), (1, 0, 0), (1, 1, -1), (1, 1, 0.5), (math.inf, 1, 0), (1, 1, math.nan)],
)
def test_grid_parameters_must_be_finite_and_unambiguous(dt, end, atol):
    with pytest.raises(ValueError):
        verify_time_grid([0, 1], dt, end, atol=atol)
