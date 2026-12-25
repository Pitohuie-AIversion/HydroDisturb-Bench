"""Offline coordinate checks for a rectangular channel mesh."""

from __future__ import annotations

import math
from collections.abc import Iterable
from itertools import pairwise
from numbers import Integral, Real


def _finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must contain finite real numbers")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} is out of range") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must contain finite real numbers")
    return number


def _edge(values: Iterable[float], name: str) -> list[float]:
    try:
        nodes = [_finite(v, name) for v in values]
    except TypeError as exc:
        raise ValueError(f"{name} must be a one-dimensional coordinate sequence") from exc
    if len(nodes) < 2 or any(a >= b for a, b in pairwise(nodes)):
        raise ValueError(f"{name} needs at least two strictly increasing coordinates")
    return nodes


def verify_channel_edges(
    bottom: Iterable[float],
    top: Iterable[float],
    left: Iterable[float],
    right: Iterable[float],
    *,
    length: float = 2.0,
    height: float = 0.2,
    atol: float = 1e-12,
) -> float:
    """Check opposite edge alignment and vertical symmetry in physical coordinates.

    Supply increasing x coordinates for the walls and increasing y coordinates
    for the inlet and outlet, all in metres. Return the largest absolute endpoint,
    alignment or reflection error in metres. Raise ValueError on invalid input or
    deviations above atol. Endpoint tolerance bands must remain disjoint.
    """
    length = _finite(length, "length")
    height = _finite(height, "height")
    atol = _finite(atol, "atol")
    if length <= 0 or height <= 0 or atol < 0 or 2 * atol >= min(length, height):
        raise ValueError("Expected positive dimensions and a smaller nonnegative tolerance")

    xb, xt = _edge(bottom, "bottom"), _edge(top, "top")
    yl, yr = _edge(left, "left"), _edge(right, "right")
    error = 0.0
    for a, b, size in ((xb, xt, length), (yl, yr, height)):
        if len(a) != len(b):
            raise ValueError("Opposite edges must have equal node counts")
        error = max(error, abs(a[0]), abs(b[0]), abs(a[-1] - size), abs(b[-1] - size))
        error = max(error, max(abs(u - v) for u, v in zip(a, b, strict=True)))
    for y in (yl, yr):
        error = max(error, max(abs(u + v - height) for u, v in zip(y, reversed(y), strict=True)))
    if error > atol:
        raise ValueError(f"Maximum channel coordinate error {error} m exceeds {atol} m")
    return error


def verify_edge_refinement(
    original: Iterable[float],
    refined: Iterable[float],
    subdivisions: Iterable[int],
    *,
    atol: float = 1e-12,
) -> float:
    """Check uniform subdivisions of each original cell in physical coordinate order.

    Supply counts from inlet to outlet, irrespective of a CAD edge's parameter
    direction. Matching top and bottom grids alone cannot detect refinement of
    the wrong end of the channel. Return the largest coordinate error in metres.
    """
    base = _edge(original, "original")
    actual = _edge(refined, "refined")
    atol = _finite(atol, "atol")
    try:
        counts = list(subdivisions)
    except TypeError as exc:
        raise ValueError("Expected one count per original cell") from exc
    if len(counts) != len(base) - 1 or any(
        isinstance(n, bool) or not isinstance(n, Integral) or n < 1 for n in counts
    ):
        raise ValueError("Expected one positive integer per original cell")
    if sum(map(int, counts)) != len(actual) - 1:
        raise ValueError("Unexpected refined edge node count")
    err = abs(actual[-1] - base[-1])
    index = 0
    for (left, right), count in zip(pairwise(base), counts, strict=True):
        step = (right - left) / int(count)
        if not math.isfinite(step) or atol < 0 or 2 * atol >= step:
            raise ValueError("Tolerance must resolve each refined cell")
        for j in range(int(count)):
            offset = abs(actual[index] - (left + j * step))
            err = max(err, offset)
            index += 1
    if err > atol:
        raise ValueError(f"Physical edge refinement error {err} m exceeds {atol} m")
    return err
