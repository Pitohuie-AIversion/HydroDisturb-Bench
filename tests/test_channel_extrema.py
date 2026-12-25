"""Analytic cases for exact extrema of one-sided Q2 wall traces."""

import numpy as np
import pytest

from hydro_disturb_bench.channel_extrema import peak, peak_difference


def _nodes(edges):
    e = np.asarray(edges)
    return np.stack((e[:-1], (e[:-1] + e[1:]) / 2, e[1:]), axis=-1)


def test_signed_extremum_interior_to_a_clipped_cell():
    edges = [-1, -0.8, 0.31, 2.0]
    u = (_nodes(edges) - 0.137) ** 2 - 3
    val, pos = peak(edges, u, left=-0.6, right=0.22)
    assert val == pytest.approx(-3)
    assert pos == pytest.approx(0.137)
    val, pos = peak(edges, u, left=0.2, right=0.4)
    assert val == pytest.approx((0.2 - 0.137) ** 2 - 3)
    assert pos == pytest.approx(0.2)


def test_one_sided_limits_and_fixed_cuts():
    e = [0, 0.3, 1]
    data = [[1, -3, -7], [4, 3, 2]]
    assert peak(e, data, left=0, right=1) == (-7, 0.3)
    assert peak(e, data, left=0.3, right=1) == (4, 0.3)
    assert peak(e, data, left=0.1, right=0.3) == (-7, 0.3)
    assert peak(e, data, left=np.nextafter(0.3, 0), right=1) == (4, 0.3)
    assert peak(e, data, left=0, right=0.15) == (-3, 0.15)
    assert peak(e, [[0, 1, 2], [9, 6, 3]], left=0.15, right=1) == (9, 0.3)


def test_exact_tie_breaks_by_position_and_left_limit():
    e = [0, 0.5, 1]
    assert peak(e, [[0, -1, -2], [2, 1, 0]], left=0, right=1) == (-2, 0.5)
    assert peak(e, [[2, 1, 0], [0, -1, -2]], left=0, right=1) == (2, 0)
    assert peak(e, np.zeros((2, 3)), left=0.117, right=1) == (0, 0.117)


def test_difference_matches_exact_polynomials_on_nonmatching_meshes():
    a = [0, 0.31, 0.32, 1]
    b = [0, 0.1, 0.41, 0.56, 1]
    xa, xb = _nodes(a), _nodes(b)
    centers = np.array([[0.12, 0.312, 0.52], [0.83, 0.31, 0.34]])
    scales = np.array([[-2, 1, 3], [9, -1, -0.3]])
    va = xa**2 + scales[..., None, None] * (2 - (xa - centers[..., None, None]) ** 2)
    vb = np.broadcast_to(xb**2, (*scales.shape, *xb.shape))
    diff, pos = peak_difference(a, va, b, vb, left=0.11, right=0.9)
    np.testing.assert_allclose(diff, 2 * scales, atol=1e-13)
    np.testing.assert_allclose(pos, centers, atol=1e-12)
    rev, rp = peak_difference(b, vb, a, va, left=0.11, right=0.9)
    np.testing.assert_array_equal(rev, -diff)
    np.testing.assert_array_equal(pos, rp)


def test_difference_includes_left_and_right_sides_of_every_jump():
    a, b = [0, 0.2, 1], [0, 0.65, 1]
    va = [[0, 1, 2], [-2, -2, -2]]
    vb = [[1, 4, 7], [0, 0, 0]]
    assert peak_difference(a, va, b, vb, left=0, right=1) == (-9, 0.65)
    assert peak_difference(a, va, b, vb, left=0.65, right=1) == (-2, 0.65)
    assert peak_difference(a, va, b, vb, left=0.2, right=0.65) == (-9, 0.65)


def test_roundoff_does_not_create_an_artificial_jump_or_mutate_inputs():
    a = np.array([0, 0.3, 1.0])
    b = np.array([-1e-15, 0.1 + 0.2, 1 + 1e-15])
    original = np.stack([a, b])
    f = [[-1, -1, -1], [2, 2, 2]]
    val, pos = peak_difference(a, f, b, f, left=0, right=1)
    assert val == 0
    assert pos == pytest.approx(0, abs=1e-14)
    np.testing.assert_array_equal([a, b], original)


def test_nearby_real_edges_in_one_mesh_are_not_merged():
    a, b = [0, 1e-13, 1], [0, 1]
    va = [[0, 3, 0], [1, 1, 1]]
    val, pos = peak_difference(a, va, b, [[0, 0, 0]], left=0, right=1)
    assert val == 3
    assert pos == pytest.approx(5e-14, abs=1e-28)


@pytest.mark.parametrize("bad", [[], [0], [1, 0], [0, 0, 1], [[0, 1]], [0, np.inf]])
def test_reject_invalid_edges(bad):
    with pytest.raises(ValueError):
        peak(bad, [[0, 1, 2]], left=0, right=1)


@pytest.mark.parametrize(
    "bad",
    [[], [0, 1, 2], [[0, 1]], [[0, np.nan, 1]], [[1j, 2, 3]], np.empty((0, 1, 3))],
)
def test_reject_invalid_traces(bad):
    with pytest.raises(ValueError):
        peak([0, 1], bad, left=0, right=1)


@pytest.mark.parametrize(
    "left,right",
    [(0.1, 0.1), (0.5, 0.3), (0, 1.1), (-0.1, 1), ([0], 1), (False, 1), (0, np.nan)],
)
def test_reject_invalid_windows(left, right):
    with pytest.raises(ValueError):
        peak([0, 1], [[0, 1, 2]], left=left, right=right)


def test_reject_mismatched_traces():
    vals = np.ones((1, 3))
    with pytest.raises(ValueError, match="endpoints"):
        peak_difference([0, 1], vals, [0, 2], vals, left=0, right=1)
    with pytest.raises(ValueError, match="Batch"):
        peak_difference([0, 1], vals, [0, 1], vals[None], left=0, right=1)


def test_reject_unrepresentable_difference():
    vals = np.full((1, 3), np.finfo(float).max)
    with pytest.raises(ValueError, match="Nonfinite"):
        peak_difference([0, 1], vals, [0, 1], -vals, left=0, right=1)
