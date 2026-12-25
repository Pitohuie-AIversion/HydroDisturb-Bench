"""Flow-normalized inlet and offline Q2 checks for a channel spanning 0 <= y <= H."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

_Array = NDArray[np.float64]


def _numbers(values: ArrayLike, name: str) -> _Array:
    try:
        a = np.asarray(values)
        if a.dtype.kind not in "iuf" or not a.size:
            raise ValueError
        a = a.astype(np.float64, copy=False)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must contain real numbers") from exc
    if not np.isfinite(a).all():
        raise ValueError(f"{name} must be finite")
    return a


def _dimensions(height: float, length: float) -> tuple[float, float, float]:
    h, width = _numbers(height, "height"), _numbers(length, "length")
    if h.ndim or width.ndim or not 0 < width <= h / 2:
        raise ValueError("Expected scalar dimensions with 0 < length <= height/2")
    h, width = float(h), float(width)
    # Each ramp integrates to 2*width/3, leaving a deficit of width/3.
    return h, width, 1.0 - (2.0 / 3.0) * (width / h)


def inlet_profile(y: ArrayLike, *, length: float, height: float = 0.2) -> _Array:
    """Return the dimensionless C1 velocity factor with unit cross-section mean.

    The distance from each wall to the start of the flat core is length
    in metres. Keep this physical length fixed when comparing meshes.
    """
    h, width, mean = _dimensions(height, length)
    y = _numbers(y, "y")
    if np.any(y < 0) or np.any(y > h):
        raise ValueError("y must lie in [0, height]")
    s = np.minimum(np.minimum(y, h - y), width) / width
    return np.asarray(s * (2 - s) / mean)


def inlet_expression(*, length: float, height: float = 0.2) -> str:
    """Build a dimensionless COMSOL factor to multiply by the prescribed mean speed."""
    h, width, mean = _dimensions(height, length)
    s = f"min(1,min(y,{h}[m]-y)/{width}[m])"
    return f"({s}*(2-{s})/{mean})"


@dataclass(frozen=True)
class InletCheck:
    """Q2 and prescribed fluxes (m²/s) and endpoint du/dy (1/s), lower then upper."""

    flux: _Array
    target_flux: _Array
    dy: _Array
    target_dy: _Array


def q2_inlet_check(
    y_edges: ArrayLike,
    velocity: ArrayLike,
    mean_speed: ArrayLike,
    *,
    length: float,
    height: float = 0.2,
) -> InletCheck:
    """Compare the inlet's Q2 trace to the continuous flow and signed derivatives.

    Give the increasing y vertices (m) and axial velocities (m/s) at alternating
    vertices and midpoints, shape (..., 2*ny+1). The prescribed mean speed is
    scalar or has the same batch shape. Derivatives point along increasing y.
    An element straddling a ramp join can introduce interpolation error even
    with exact nodal values. Align vertices with both joins for exact Q2 flux.
    """
    h, width, mean = _dimensions(height, length)
    y = _numbers(y_edges, "y_edges")
    if y.ndim != 1 or y.size < 2 or y[0] != 0 or y[-1] != h or np.any(y[1:] <= y[:-1]):
        raise ValueError("y_edges must increase strictly from 0 to height")
    u = _numbers(velocity, "velocity")
    if not u.ndim or u.shape[-1] != 2 * y.size - 1:
        raise ValueError("velocity must include each vertex and midpoint")
    speed = _numbers(mean_speed, "mean_speed")
    if speed.ndim and speed.shape != u.shape[:-1]:
        raise ValueError("mean_speed must be scalar or match the velocity batch dimensions")
    speed = np.broadcast_to(speed, u.shape[:-1])

    with np.errstate(over="raise", invalid="raise", divide="raise"):
        try:
            size = np.diff(y)
            # Simpson integration and endpoint derivatives are exact for each Q2 piece.
            left, mid, right = u[..., :-1:2], u[..., 1::2], u[..., 2::2]
            flux = np.sum(size * ((left + 4 * mid + right) / 6), axis=-1)
            lower = (3 * (u[..., 1] - u[..., 0]) - (u[..., 2] - u[..., 1])) / size[0]
            upper = (3 * (u[..., -1] - u[..., -2]) - (u[..., -2] - u[..., -3])) / size[-1]
            slope = 2 * (speed / width) / mean
            return InletCheck(
                flux=np.asarray(flux),
                target_flux=np.asarray(speed * h),
                dy=np.stack((lower, upper), axis=-1),
                target_dy=np.stack((slope, -slope), axis=-1),
            )
        except FloatingPointError as exc:
            raise ValueError("Inlet calculation exceeds finite precision") from exc
