"""Analytic checks for nonuniform mesh integration and field sampling."""

import numpy as np
import pytest

from hydro_disturb_bench.channel_quadrature import common_rule, q2_wall_shear, sample_tensor

X = np.array([-0.1, 0.0, 0.0042, 0.31, 2.0])
Y = np.array([0.0, 0.0003, 0.064, 0.2])


def _nodes(e, degree):
    if degree == 1:
        return e
    out = np.empty(2 * e.size - 1)
    out[::2] = e
    out[1::2] = (e[1:] + e[:-1]) / 2
    return out


@pytest.mark.parametrize("order", [1, 2, 3, 5, np.int64(4)])
def test_exact_polynomial_moments_on_each_piece(order):
    b = np.array([-0.1, 0.011, 0.05, 0.31, 0.32, 2.0])
    q, w = common_rule(X, b, order=order)
    edges = np.union1d(X, b)
    assert q.shape == w.shape == ((len(edges) - 1) * order,)
    assert (np.diff(q) > 0).all() and (w > 0).all()
    q = q.reshape(-1, order)
    w = w.reshape(-1, order)
    a, b = edges[:-1], edges[1:]
    assert (q > a[:, None]).all() and (q < b[:, None]).all()
    for power in range(2 * order):
        exact = (b ** (power + 1) - a ** (power + 1)) / (power + 1)
        np.testing.assert_allclose((w * q**power).sum(axis=1), exact, rtol=1e-12, atol=1e-18)


def test_merges_nearly_coincident_boundaries_symmetrically():
    a = [0, 0.3, 2.0]
    b = [1e-14, 0.1 + 0.2, 0.8, 2 + 1e-13]
    q, w = common_rule(a, b)
    assert len(q) == 9
    assert w.sum() == pytest.approx(2.0, abs=1e-12)
    np.testing.assert_array_equal((q, w), common_rule(b, a))
    assert a == [0, 0.3, 2.0]


def test_preserves_a_very_short_physical_interval():
    q, w = common_rule([0, 1e-13, 1], [0, 1])
    assert len(q) == 6
    assert np.sum(w[:3]) == pytest.approx(1e-13, rel=1e-14, abs=0)


@pytest.mark.parametrize("degree", [1, 2])
def test_reproduces_tensor_polynomial_and_preserves_prefix_and_query_order(degree):
    def evaluate(x, y):
        z = (0.5 - 2 * x + 3 * y - 0.2 * x * y) ** degree
        return np.stack([z, 1 - z, 2 * z], axis=0)

    x, y = np.meshgrid(_nodes(X, degree), _nodes(Y, degree))
    field = evaluate(x, y)
    batch = np.stack([field, -field])
    xq = np.array([X[0], 2, 0.007, 0.013, X[2], 0])
    yq = np.array([0.074, 0.2, 0.001, 0, Y[1]])
    actual = sample_tensor(batch, X, Y, xq, yq, degree=degree)
    expected = evaluate(*np.meshgrid(xq, yq))
    assert actual.shape == (2, 3, len(yq), len(xq))
    np.testing.assert_allclose(actual, [expected, -expected], atol=2e-14, rtol=1e-13)


@pytest.mark.parametrize("degree", [1, 2])
def test_reproduces_arbitrary_nodal_values_at_shared_boundaries_and_midpoints(degree):
    x, y = _nodes(X, degree), _nodes(Y, degree)
    field = np.random.default_rng(340).normal(size=(y.size, x.size))
    result = sample_tensor(field, X, Y, x, y, degree=degree)
    np.testing.assert_allclose(result, field, rtol=1e-13, atol=1e-13)


def test_piecewise_quadratic_difference_squared_with_nonmatching_knots():
    xa, xb = np.array([0, 0.2, 1]), np.array([0, 0.6, 1])
    ya, yb = np.array([0, 0.1, 1]), np.array([0, 0.5, 0.9, 1])
    xq, wx = common_rule(xa, xb)
    yq, wy = common_rule(ya, yb)

    def ramp(x, a):
        return np.maximum(x - a, 0.0) ** 2

    def sample(xe, ye):
        x, y = np.meshgrid(_nodes(xe, 2), _nodes(ye, 2))
        return sample_tensor(ramp(x, xe[1]) * y**2, xe, ye, xq, yq, degree=2)

    delta = sample(xa, ya) - sample(xb, yb)
    # Integrate x from .2 to .6 and .6 to 1 analytically, then integrate y**4.
    exact = (0.4**5 / 5 + 0.8**2 * (0.6**3 - 0.2**3) / 3) / 5
    assert wy @ delta**2 @ wx == pytest.approx(exact, rel=1e-13)


def test_query_roundoff_at_endpoints_and_singletons():
    values = np.arange(4).reshape(2, 2)
    out = sample_tensor(values, [0, 1], [0, 1], [-1e-14], [1 + 1e-14], degree=np.int32(1))
    np.testing.assert_array_equal(out, [[2.0]])


@pytest.mark.parametrize("order", [True, False, 0, -1, 2.1, "3", None])
def test_reject_bad_order(order):
    with pytest.raises(ValueError):
        common_rule(X, X, order=order)


@pytest.mark.parametrize("other", [[0, 2], [-0.1, 2.001], [-0.10001, 2.0]])
def test_reject_mismatched_extent(other):
    with pytest.raises(ValueError):
        common_rule(X, other)


@pytest.mark.parametrize(
    "bad",
    [[], [0], [0, 1, 1], [1, 0], [[0, 1]], ["0", "1"], [0, np.inf], [np.nan, 1], [0, 1j]],
)
def test_reject_bad_edges(bad):
    with pytest.raises(ValueError):
        common_rule(bad, bad)
    with pytest.raises(ValueError):
        sample_tensor(np.ones((2, 2)), bad, [0, 1], [0.5], [0.5], degree=1)


@pytest.mark.parametrize("degree", [True, 3, 0, -1, 1.0, "1", None])
def test_reject_bad_degree(degree):
    with pytest.raises(ValueError):
        sample_tensor(np.ones((2, 2)), [0, 1], [0, 1], [0.5], [0.5], degree=degree)


@pytest.mark.parametrize(
    "bad",
    [[], [0.5, -0.000001], [1.00001], [[0.55]], 0.2, [np.nan], [np.inf], ["a"], [1j], [True]],
)
def test_reject_bad_queries(bad):
    for xs, ys in ((bad, [0.1]), ([0.1], bad)):
        with pytest.raises(ValueError):
            sample_tensor(np.ones((2, 2)), [0, 1], [0, 1], xs, ys, degree=1)


@pytest.mark.parametrize(
    "values",
    [
        [[1, 2, 3], [4, 5, 6]],
        [[1], [2, 3]],
        [[0, np.nan], [1, 2]],
        [[2, 0], [np.inf, 1]],
        [1, 2, 3, 4],
        np.zeros((0, 2, 2)),
        np.zeros((2, 2), dtype=complex),
    ],
)
def test_reject_bad_values(values):
    with pytest.raises(ValueError):
        sample_tensor(values, [0, 1], [0, 1], [0.5], [0.5], degree=1)


def test_poiseuille_wall_shear_on_nonuniform_channel():
    x, y = np.meshgrid(_nodes(X, 2), _nodes(Y, 2))
    peak = 0.013
    height = Y[-1] - Y[0]
    u = 4 * peak * (y - Y[0]) * (Y[-1] - y) / height**2
    tau = q2_wall_shear([u, np.zeros_like(x)], X, Y)
    assert tau.shape == (2, X.size - 1, 3)
    np.testing.assert_allclose(tau, 0.001 * 4 * peak / height, rtol=1e-13)


def test_linear_shear_reverses_sign_between_walls():
    # A single cell uses the same three y nodes for both one-sided gradients.
    u = np.array([[2, 2, 2], [3, 3, 3], [4, 4, 4]])
    tau = q2_wall_shear([u, u * 0], [-2, 1], [1, 5], viscosity=3.0)
    np.testing.assert_allclose(tau, [[[1.5] * 3], [[-1.5] * 3]])


def test_cross_gradient_distinct_one_sided_x_limits_at_cell_edges():
    # v is continuous, but its slopes at x=1 are +2 on the left and -1 on the right.
    v = np.tile([0.0, 0.25, 1.0, 0.0, -1.0], (3, 1))
    tau = q2_wall_shear([np.zeros_like(v), v], [0, 1, 3], [0, 1], viscosity=2)
    np.testing.assert_allclose(tau[0], [[0, 2, 4], [-2, -2, -2]])
    np.testing.assert_allclose(tau[1], -tau[0])


def test_q2_wall_both_derivatives_and_multiple_prefix_axes():
    x, y = np.meshgrid(_nodes(X, 2), _nodes(Y, 2))
    u = (x**2 + 3 * x + 1) * (y**2 - 2 * y)
    v = (x**2 - x) * (2 * y**2 + 1)
    scales = np.array([[1, 0, -1], [0.5, 4, 8]])[..., None, None]
    velocity = np.stack([u * scales, v * scales])
    result = q2_wall_shear(velocity, X, Y, viscosity=0.75)
    assert result.shape == (2, 2, 3, X.size - 1, 3)
    q = np.stack([X[:-1], (X[:-1] + X[1:]) / 2, X[1:]], axis=-1)
    for i, wall in enumerate((Y[0], Y[-1])):
        uy = (q**2 + 3 * q + 1) * (2 * wall - 2)
        vx = (2 * q - 1) * (2 * wall**2 + 1)
        expected = (-1) ** i * 0.75 * (uy + vx) * scales
        np.testing.assert_allclose(result[i], expected, atol=2e-12, rtol=1e-12)


@pytest.mark.parametrize("mu", [0, -1, True, None, np.nan, np.inf, [1.0], "0.001", 1j])
def test_bad_viscosity(mu):
    with pytest.raises(ValueError, match="viscosity"):
        q2_wall_shear(np.zeros((2, 3, 3)), [0, 1], [0, 1], viscosity=mu)


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((3, 3)),
        np.zeros((1, 3, 3)),
        np.zeros((3, 3, 3)),
        np.zeros((2, 0, 3, 3)),
        np.zeros((2, 3, 5)),
        np.zeros((2, 5, 3)),
        np.full((2, 3, 3), np.inf),
        np.full((2, 3, 3), np.nan),
        np.zeros((2, 3, 3), dtype=complex),
    ],
)
def test_bad_wall_velocity(bad):
    with pytest.raises(ValueError, match="velocity"):
        q2_wall_shear(bad, [0, 1], [0, 1])


@pytest.mark.parametrize("bad", [[0, 0], [1, 0], [np.nan, 3], [0], [0, np.inf]])
def test_bad_wall_edges(bad):
    for x, y in ((bad, [0, 1]), ([0, 1], bad)):
        with pytest.raises(ValueError):
            q2_wall_shear(np.zeros((2, 3, 3)), x, y)


def test_overflow_in_wall_gradient():
    data = np.zeros((2, 3, 3))
    data[0, 1] = np.finfo(float).max
    with pytest.raises(ValueError, match="finite precision"):
        q2_wall_shear(data, [0, 1], [0, 1])
