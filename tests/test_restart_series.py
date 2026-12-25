"""Continuity and indexing contracts for offline restart histories."""

import numpy as np
import pytest

from hydro_disturb_bench.restart_series import join_segments


def test_two_seams_nonuniform_grid_and_multicomponent_frames():
    t = np.array([0, 0.01, 0.013, 0.03, 0.05])
    u = np.arange(30.0).reshape(5, 2, 3)
    second = u[2:4].copy()
    second[0] += 1
    second[1] -= 2
    last = u[3:].copy()
    last[0] -= 5
    segments = [(t[:3], u[:3]), (t[2:4], second), (t[3:], last)]
    result = join_segments(t, iter(segments))
    np.testing.assert_array_equal(result.indices, [2, 3])
    np.testing.assert_array_equal(result.times, t)
    expected = u.copy()
    expected[3] -= 2
    np.testing.assert_array_equal(result.values, expected)
    np.testing.assert_array_equal(result.jumps[0], np.ones((2, 3)))
    np.testing.assert_array_equal(result.jumps[1], -3 * np.ones((2, 3)))
    assert not np.shares_memory(result.times, t)
    assert not np.shares_memory(result.values, u)


def test_dense_output_roundoff_and_seam_sign():
    grid = np.arange(161) * 0.00025
    t1 = np.linspace(0, 0.02, 81)
    t2 = np.linspace(np.nextafter(0.02, 1), 0.04, 81)
    result = join_segments(grid, [(t1, np.full(81, 7, np.uint8)), (t2, np.zeros(81, np.uint8))])
    np.testing.assert_array_equal(result.times, grid)
    np.testing.assert_array_equal(result.indices, [80])
    np.testing.assert_array_equal(result.jumps, [-7.0])
    np.testing.assert_array_equal(result.values[79:82], [7, 7, 0])


@pytest.mark.parametrize("shape", [(), (2,), (2, 1, 3)])
def test_uninterrupted_solve_has_no_seams(shape):
    x = np.ones((3, *shape))
    z = join_segments([-1, 0, 3], [([-1, 0, 3], x)])
    assert z.jumps.shape == (0, *shape)
    assert z.indices.shape == (0,)
    assert z.indices.dtype == np.intp
    np.testing.assert_array_equal(z.values, x)


@pytest.mark.parametrize(
    "history",
    [
        [],
        [[0, 1]],
        [[1, 2, 3]],
        [[0, 1], [2, 3]],  # missing shared time
        [[0, 1, 2], [1, 2, 3]],  # two shared times
        [[0, 1], [0, 1, 2, 3]],  # replayed prefix
        [[0, 1], [1], [1, 2, 3]],  # no advance
        [[0, 1], [1, 2, 3, 4]],
        [[0, 1], [1, 1, 3]],
        [[0, 1], [1, 3, 2]],
        [[0, 1], [1, np.nan, 3]],
        [[0, 1], [1, np.inf, 3]],
        [[0, 1], [1 + 1e-9, 2, 3]],
        [[0, 1], [1, 2 + 1e-8, 3]],
    ],
)
def test_reject_missing_replayed_or_shifted_frames(history):
    with pytest.raises(ValueError):
        join_segments([0, 1, 2, 3], [(t, np.zeros(len(t))) for t in history])


def test_roundoff_tolerance_cannot_hide_misalignment_on_tiny_cells():
    t = [0, 1e-15, 2e-15]
    with pytest.raises(ValueError):
        join_segments(t, [([0, 1.6e-15, 2e-15], [0, 1, 2])])


@pytest.mark.parametrize(
    "bad",
    [None, [], [0], [1, 0], [0, 0], [0, np.inf], [0, np.nan], [[0, 1]], [False, True]],
)
def test_invalid_expected_grid(bad):
    with pytest.raises(ValueError):
        join_segments(bad, [([0, 1], [0, 1])])


@pytest.mark.parametrize(
    "bad",
    [None, 4, [], [1], [0, 1, 2], [np.inf, 1], [0, np.nan], ["1", "2"], [1j, 2], [[], []]],
)
def test_invalid_values(bad):
    with pytest.raises(ValueError):
        join_segments([0, 1], [([0, 1], bad)])


def test_no_broadcasting_between_frames():
    with pytest.raises(ValueError, match="frame shape"):
        join_segments([0, 1, 2], [([0, 1], [1, 2]), ([1, 2], [[2], [3]])])


@pytest.mark.parametrize("bad", [None, [None], [([0, 1],)], [([0, 1], [1, 2], 3)]])
def test_invalid_segment_pairs(bad):
    with pytest.raises(ValueError):
        join_segments([0, 1], bad)


def test_unrepresentable_jump():
    big = np.finfo(float).max
    with pytest.raises(ValueError, match="jump"):
        join_segments([0, 1, 2], [([0, 1], [0, big]), ([1, 2], [-big, 0])])
