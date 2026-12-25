"""Exact-in-cell extrema of offline, possibly discontinuous Q2 channel traces."""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike, NDArray

from .channel_quadrature import _edges, _numeric, _tolerance

_Array = NDArray[np.float64]


def _trace(edges: ArrayLike, vals: ArrayLike) -> tuple[_Array, _Array]:
    e = _edges(edges, "edges")
    v = _numeric(vals, "vals")
    if not v.size or v.shape[-2:] != (e.size - 1, 3):
        raise ValueError("vals must have shape (..., number of cells, 3)")
    return e, v


def _aligned(a: _Array, b: _Array, tol: float) -> tuple[_Array, _Array]:
    # A tiny sliver between nominally coincident jumps can give a spurious peak.
    if any(abs(float(a[i]) - float(b[i])) > tol for i in (0, -1)):
        raise ValueError("Mesh endpoints must agree")
    both = np.concatenate((a, b))
    ids = np.argsort(both)
    pairs = np.flatnonzero(np.diff(both[ids]) <= tol)
    ia, ib = ids[pairs], ids[pairs + 1]
    both[ia] = both[ib] = both[ia] + 0.5 * (both[ib] - both[ia])
    return both[: a.size], both[a.size :]


def _window(edges: _Array, left: float, right: float, tol: float) -> _Array:
    start, stop = _numeric(left, "left"), _numeric(right, "right")
    if start.ndim or stop.ndim or start >= stop:
        raise ValueError("Expected scalar left < right")
    bounds = np.array([start, stop])
    for j, value in enumerate(bounds):
        nearest = edges[np.argmin(abs(edges - value))]
        if abs(nearest - value) <= tol:
            bounds[j] = nearest
    lo, hi = bounds
    if lo < edges[0] or hi > edges[-1] or lo >= hi:
        raise ValueError("Window must span a resolvable interval inside the mesh")
    return np.r_[lo, edges[(lo < edges) & (edges < hi)], hi]


def _pieces(e: _Array, vals: _Array, cuts: _Array) -> tuple[_Array, _Array, _Array]:
    # Evaluate both limits from the same source element, even at a shared edge.
    i = np.searchsorted(e, cuts[:-1], side="right") - 1
    h = e[i + 1] - e[i]
    start = (cuts[:-1] - e[i]) / h
    end = (cuts[1:] - e[i]) / h
    lo, mid, hi = np.moveaxis(np.take(vals, i, axis=-2), -1, 0)
    c = 2 * ((mid - lo) + (mid - hi))

    def at(t):
        return (1 - t) * lo + t * hi + t * (1 - t) * c

    # On each clipped piece the quadratic coefficient scales with width squared.
    return at(start), at(end), c * (np.diff(cuts) / h) ** 2


def _peak(cuts: _Array, lo: _Array, hi: _Array, c: _Array) -> tuple[_Array, _Array]:
    # p(s) = (1-s)*lo + s*hi + c*s*(1-s). Only an interior stationary
    # point can improve upon the endpoints. Skip division on linear pieces.
    delta = hi - lo
    inside = abs(delta) < abs(c)
    ratio = np.divide(delta, c, out=np.zeros_like(delta), where=inside)
    s = np.where(inside, 0.5 * (1 + ratio), 0.0)
    station = (1 - s) * lo + s * hi + s * (1 - s) * c
    values = np.stack((lo, station, hi), axis=-1)
    shape = values.shape[:-2] + (-1,)
    values = values.reshape(shape)
    pos = np.stack(
        np.broadcast_arrays(cuts[:-1], cuts[:-1] + s * np.diff(cuts), cuts[1:]), axis=-1
    ).reshape(shape)
    if not np.isfinite(values).all():
        raise ValueError("Nonfinite quadratic extrema")
    best = np.argmax(abs(values), axis=-1)[..., None]
    return (
        np.take_along_axis(values, best, axis=-1)[..., 0],
        np.take_along_axis(pos, best, axis=-1)[..., 0],
    )


def peak(edges: ArrayLike, vals: ArrayLike, *, left: float, right: float) -> tuple[_Array, _Array]:
    """Return signed value and x where a Q2 trace has the largest magnitude.

    The last two axes of vals hold cells and their left, midpoint and right
    values. Both limits of each interior jump count. At the window endpoints
    only the limits inside the interval count. Exact ties prefer smaller x,
    then the left-hand trace. Near-coincident cuts snap to mesh edges.
    """
    e, v = _trace(edges, vals)
    cuts = _window(e, left, right, _tolerance(e))
    with np.errstate(over="ignore", invalid="ignore"):
        return _peak(cuts, *_pieces(e, v, cuts))


def peak_difference(
    edges_a: ArrayLike,
    vals_a: ArrayLike,
    edges_b: ArrayLike,
    vals_b: ArrayLike,
    *,
    left: float,
    right: float,
) -> tuple[_Array, _Array]:
    """Return signed a-b and x at the maximum absolute difference.

    Use the union of the two meshes over the window, aligning coincident
    edges within the tolerance used by channel_quadrature.common_rule.
    Both meshes must span the same domain and batch axes must match.
    Endpoint and tie conventions follow peak().
    """
    a, va = _trace(edges_a, vals_a)
    b, vb = _trace(edges_b, vals_b)
    if va.shape[:-2] != vb.shape[:-2]:
        raise ValueError("Batch dimensions must match")
    tol = min(_tolerance(a), _tolerance(b))
    a, b = _aligned(a, b, tol)
    cuts = _window(np.union1d(a, b), left, right, tol)
    with np.errstate(over="ignore", invalid="ignore"):
        la, ra, ca = _pieces(a, va, cuts)
        lb, rb, cb = _pieces(b, vb, cuts)
        return _peak(cuts, la - lb, ra - rb, ca - cb)
