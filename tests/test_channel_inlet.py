"""Analytic checks for a flux-preserving, wall-compatible channel inlet."""

import numpy as np
import pytest

from hydro_disturb_bench.channel_inlet import inlet_expression, inlet_profile, q2_inlet_check


def _nodes(y):
    nodes = np.empty(2 * len(y) - 1)
    nodes[::2] = y
    nodes[1::2] = (y[:-1] + y[1:]) / 2
    return nodes


def test_zero_walls_symmetric_ramps_and_flat_core():
    y = [0, 0.01, 0.02, 0.07, 0.18, 0.19, 0.2]
    normalized = inlet_profile(y, length=0.02)
    expected = np.array([0, 0.75, 1, 1, 1, 0.75, 0]) * (15 / 14)
    np.testing.assert_allclose(normalized, expected, rtol=2e-15)
    assert inlet_profile(0.1, length=0.02) == pytest.approx(15 / 14)


def test_half_height_ramps_reduce_to_a_parabola():
    y = np.linspace(0, 1, 51)
    np.testing.assert_allclose(inlet_profile(y, length=0.5, height=1), 6 * y * (1 - y))
    result = q2_inlet_check([0, 1], [0, 1.5, 0], 1, length=0.5, height=1)
    assert result.flux == pytest.approx(1)
    np.testing.assert_allclose(result.dy, [6, -6])
    np.testing.assert_allclose(result.target_dy, [6, -6])


def test_expression_uses_metre_units_and_normalization():
    s = "min(1,min(y,0.5[m]-y)/0.125[m])"
    assert inlet_expression(height=0.5, length=0.125) == f"({s}*(2-{s})/{5 / 6})"


@pytest.mark.parametrize("cells", [1, 2, 8, 16])
def test_fixed_ramp_width_with_aligned_vertices_conserves_flow_and_slope(cells):
    ramp = np.linspace(0, 0.001, cells + 1)
    y = np.r_[ramp, 0.036, 0.1, 0.152, 0.2 - ramp[::-1]]
    speeds = np.array([[0.01, 0.0105], [-0.01, 0]])
    values = speeds[..., None] * inlet_profile(_nodes(y), length=0.001)
    check = q2_inlet_check(y, values, speeds, length=0.001)
    assert check.dy.shape == (2, 2, 2)
    np.testing.assert_allclose(check.flux, speeds * 0.2, rtol=1e-14)
    np.testing.assert_allclose(check.flux, check.target_flux, rtol=1e-14)
    np.testing.assert_allclose(check.dy, check.target_dy, rtol=2e-12)
    np.testing.assert_allclose(check.dy[..., 0], 2000 * speeds * 300 / 299, rtol=1e-13)


def test_cell_spanning_both_ramps_reveals_discrete_flow_and_gradient_errors():
    # Continuous profile has mean 1 and peak 6/5. Its single-cell Q2 interpolant
    # has the same peak, with mean only 4/5 and wall slope magnitudes 24/5.
    values = inlet_profile([0, 0.5, 1], length=0.25, height=1)
    check = q2_inlet_check([0, 1], values, 1, length=0.25, height=1)
    assert check.flux == pytest.approx(0.8)
    assert check.target_flux == pytest.approx(1)
    np.testing.assert_allclose(check.dy, [4.8, -4.8])
    np.testing.assert_allclose(check.target_dy, [9.6, -9.6])


def test_asymmetric_quadratic_trace_and_broadcast_scalar_mean():
    y = np.array([0, 0.01, 0.04, 0.17, 0.2])
    q = _nodes(y)
    u = 1 + 2 * q + 3 * q**2
    check = q2_inlet_check(y, [u, -u], 0, length=0.02)
    np.testing.assert_allclose(check.flux, [0.248, -0.248])
    np.testing.assert_allclose(check.dy, [[2, 3.2], [-2, -3.2]])
    np.testing.assert_array_equal(check.target_flux, np.zeros(2))
    np.testing.assert_array_equal(check.target_dy, np.zeros((2, 2)))


@pytest.mark.parametrize("bad", [0, -1, True, "0.1", [0.1], np.nan, np.inf, 1j, None])
def test_reject_invalid_dimensions(bad):
    for kwargs in (dict(height=bad, length=0.001), dict(length=bad)):
        with pytest.raises(ValueError):
            inlet_profile([0.05], **kwargs)
        with pytest.raises(ValueError):
            inlet_expression(**kwargs)
        with pytest.raises(ValueError):
            q2_inlet_check([0, 0.2], [0, 1, 0], 1, **kwargs)


def test_reject_overlapping_ramps():
    with pytest.raises(ValueError, match="length"):
        inlet_profile(0.01, length=np.nextafter(0.1, 1))


@pytest.mark.parametrize("bad", [[], [-1e-10], [0.201], [np.nan], np.inf, [1j], "0.01", True])
def test_reject_bad_coordinate(bad):
    with pytest.raises(ValueError, match="y"):
        inlet_profile(bad, length=0.001)


@pytest.mark.parametrize(
    "bad",
    [[], [0], [0.001, 0.2], [0, 0.3], [0, 0, 0.2], [0, 0.1, 0.09, 0.2], [[0, 0.2]], [0, np.nan]],
)
def test_reject_bad_mesh(bad):
    with pytest.raises(ValueError, match="y_edges"):
        q2_inlet_check(bad, [0, 1, 0], 1, length=0.005)


@pytest.mark.parametrize("bad", [[], [0, 1], [0, 1, 0, 1], 1, [0, np.inf, 0], [0, 1j, 0]])
def test_reject_bad_velocity(bad):
    with pytest.raises(ValueError, match="velocity"):
        q2_inlet_check([0, 0.2], bad, 1, length=0.005)


@pytest.mark.parametrize("bad", [[0.1], [[0.1], [0.2]], [1, np.nan], True, "1"])
def test_reject_bad_mean_speed(bad):
    with pytest.raises(ValueError, match="mean_speed"):
        q2_inlet_check([0, 0.2], np.ones((2, 3)), bad, length=0.005)


def test_reject_overflow():
    with pytest.raises(ValueError, match="finite precision"):
        q2_inlet_check([0, 0.2], [0, 1, 0], np.finfo(float).max, length=0.005)
