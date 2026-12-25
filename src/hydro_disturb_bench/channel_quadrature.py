"""Offline quadrature and Q1/Q2 sampling for axis-aligned rectangular meshes."""

from __future__ import annotations

from numbers import Integral

import numpy as np
from numpy.typing import ArrayLike, NDArray

_Array = NDArray[np.float64]


def _numeric(data: ArrayLike, name: str) -> _Array:
    try:
        a = np.asarray(data)
        if a.dtype.kind not in "iuf":
            raise ValueError(f"{name} must be real")
        out = a.astype(np.float64, copy=False)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{name} must contain real numbers") from exc
    if not np.isfinite(out).all():
        raise ValueError(f"{name} must be finite")
    return out


def _edges(data: ArrayLike, name: str) -> _Array:
    e = _numeric(data, name)
    if e.ndim != 1 or e.size < 2 or np.any(e[1:] <= e[:-1]):
        raise ValueError(f"{name} must be a strictly increasing vector of at least two edges")
    if not np.isfinite(float(e[-1]) - float(e[0])):
        raise ValueError(f"{name} span must be finite")
    return e


def _tolerance(e: _Array) -> float:
    # Prevent near-duplicate edges from merging two distinct cells of the same mesh.
    scale = max(abs(e[0]), abs(e[-1]))
    tol = 1e-12 * (e[-1] - e[0]) + 8 * np.finfo(float).eps * scale
    return min(tol, 0.25 * np.diff(e).min())


def common_rule(edges_a: ArrayLike, edges_b: ArrayLike, *, order: int = 3) -> tuple[_Array, _Array]:
    """Return ascending points and physical weights on a common 1D partition.

    Each cell of the merged partition gets its own Gauss-Legendre rule. Three
    points integrate products of piecewise quadratics exactly up to roundoff.
    Nearly coincident edges are averaged within a mesh-scaled tolerance.
    """
    if isinstance(order, bool) or not isinstance(order, Integral) or order < 1:
        raise ValueError("order must be a positive integer")
    a, b = _edges(edges_a, "edges_a"), _edges(edges_b, "edges_b")
    tol = min(_tolerance(a), _tolerance(b))
    if any(abs(float(a[i]) - float(b[i])) > tol for i in (0, -1)):
        raise ValueError("Mesh endpoints must agree")

    edges = np.sort(np.concatenate((a, b)))
    pairs = np.flatnonzero(np.diff(edges) <= tol)
    edges[pairs] += (edges[pairs + 1] - edges[pairs]) * 0.5
    edges = np.delete(edges, pairs + 1)
    nodes, weights = np.polynomial.legendre.leggauss(int(order))
    half_width = np.diff(edges)[:, None] * 0.5
    q = (edges[:-1, None] + half_width * (nodes + 1.0)).ravel()
    w = (half_width * weights).ravel()
    if np.any(w <= 0) or np.any(q[1:] <= q[:-1]) or not np.isfinite(q).all():
        raise ValueError("Quadrature cannot resolve this mesh at float64 precision")
    return q, w


def _basis(e: _Array, query: ArrayLike, degree: int, name: str):
    q = _numeric(query, name)
    if q.ndim != 1 or not q.size:
        raise ValueError(f"{name} must be a nonempty vector")
    tol = _tolerance(e)
    if q.min() < e[0] - tol or q.max() > e[-1] + tol:
        raise ValueError(f"{name} lies outside the mesh")
    q = np.clip(q, e[0], e[-1])
    i = np.searchsorted(e, q, side="right").clip(1, e.size - 1) - 1
    t = (q - e[i]) / (e[i + 1] - e[i])
    if degree == 1:
        return i, (1 - t, t)
    return 2 * i, ((1 - t) * (1 - 2 * t), 4 * t * (1 - t), t * (2 * t - 1))


def sample_tensor(
    values: ArrayLike,
    x_edges: ArrayLike,
    y_edges: ArrayLike,
    xq: ArrayLike,
    yq: ArrayLike,
    *,
    degree: int,
) -> _Array:
    """Sample a continuous nodal field on the Cartesian product of xq and yq.

    Supply data shaped (..., degree*ny+1, degree*nx+1), with nodes in
    increasing physical order. Q2 uses the midpoint of each physical cell
    as the additional node on each axis. The result has shape
    (..., len(yq), len(xq)) and follows the original order of each query.
    """
    if isinstance(degree, bool) or not isinstance(degree, Integral) or degree not in (1, 2):
        raise ValueError("degree must be 1 or 2")
    x, y = _edges(x_edges, "x_edges"), _edges(y_edges, "y_edges")
    a = _numeric(values, "values")
    shape = (int(degree) * (y.size - 1) + 1, int(degree) * (x.size - 1) + 1)
    if not a.size or a.shape[-2:] != shape:
        raise ValueError(f"values must have trailing dimensions {shape}")
    ix, wx = _basis(x, xq, degree, "xq")
    iy, wy = _basis(y, yq, degree, "yq")

    # Interpolate one axis at a time to avoid a full table of cell stencils.
    mid = np.take(a, ix, axis=-1) * wx[0]
    for j, basis in enumerate(wx[1:], 1):
        mid += np.take(a, ix + j, axis=-1) * basis
    result = np.take(mid, iy, axis=-2) * wy[0][:, None]
    for j, basis in enumerate(wy[1:], 1):
        result += np.take(mid, iy + j, axis=-2) * basis[:, None]
    if not np.isfinite(result).all():
        raise ValueError("Nonfinite interpolation result")
    return result


def q2_wall_shear(
    velocity: ArrayLike,
    x_edges: ArrayLike,
    y_edges: ArrayLike,
    *,
    viscosity: float = 0.001,
) -> _Array:
    """Return signed x-directed fluid traction on the lower and upper walls.

    The first input axis holds (u, v) in m/s. The trailing axes hold Q2
    nodal values in increasing y and x, with shape (2*ny+1, 2*nx+1).
    Coordinates are in metres and dynamic viscosity is in Pa s.

    The result in Pa has shape (2, ..., nx, 3). Each cell retains its own
    traces at the left end, midpoint and right end. Using interior limits,
    the lower wall gets mu*(du/dy + dv/dx) and the upper gets its negative.
    """
    x, y = _edges(x_edges, "x_edges"), _edges(y_edges, "y_edges")
    uv = _numeric(velocity, "velocity")
    shape = (2 * y.size - 1, 2 * x.size - 1)
    if uv.ndim < 3 or not uv.size or uv.shape[0] != 2 or uv.shape[-2:] != shape:
        raise ValueError(f"velocity must have two components and trailing dimensions {shape}")
    mu = _numeric(viscosity, "viscosity")
    if mu.ndim or mu <= 0:
        raise ValueError("viscosity must be a positive scalar")

    dx = np.diff(x)[:, None]
    nodes = 2 * np.arange(x.size - 1)[:, None] + np.arange(3)
    walls = []
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        try:
            for sign, dy in ((1, y[1] - y[0]), (-1, y[-1] - y[-2])):
                # Traverse y into the fluid at each wall, including the sign in du/dy.
                u, v = uv[..., ::sign, :]
                u0, um, u1 = u[..., 0, :], u[..., 1, :], u[..., 2, :]
                inward = (3 * (um - u0) - (u1 - um)) / dy
                trace = v[..., 0, :]
                left = trace[..., 1::2] - trace[..., :-1:2]
                right = trace[..., 2::2] - trace[..., 1::2]
                vx = np.stack((3 * left - right, left + right, 3 * right - left), axis=-1) / dx
                walls.append(mu * (inward[..., nodes] + sign * vx))
        except FloatingPointError as exc:
            raise ValueError("Wall shear exceeds finite precision") from exc
    return np.stack(walls)
