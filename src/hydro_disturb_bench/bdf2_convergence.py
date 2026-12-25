"""Offline checks for fixed-step BDF2 refinement on a common sampling grid."""

from __future__ import annotations

import math
from collections.abc import Iterable
from itertools import pairwise
from numbers import Real


def _real(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(f"{name} must contain finite real numbers")
    return float(value)


def _vector(values: Iterable[float], name: str) -> list[float]:
    try:
        result = [_real(x, name) for x in values]
    except TypeError as exc:
        raise ValueError(f"{name} must be a one-dimensional series") from exc
    if not result:
        raise ValueError(f"{name} must be nonempty")
    return result


def observed_orders(series: Iterable[Iterable[float]]) -> list[dict[str, float]]:
    """Compare each consecutive triple of runs at dt, dt/2 and dt/4.

    Supply one scalar trajectory per run, already sampled at the same times.
    Orders use unnormalized L2 differences. A cosine near +1 indicates that
    successive differences also agree in direction.
    """
    runs = [_vector(row, f"series[{i}]") for i, row in enumerate(series)]
    if len(runs) < 3 or any(len(row) != len(runs[0]) for row in runs):
        raise ValueError("Expected at least three equal-length trajectories")

    differences = []
    for i, (a, b) in enumerate(pairwise(runs)):
        delta = [x - y for x, y in zip(a, b, strict=True)]
        norm = math.hypot(*delta)
        if norm == 0 or not math.isfinite(norm):
            raise ValueError(f"Order undefined for runs {i} and {i + 1} with L2 difference {norm}")
        differences.append((norm, [x / norm for x in delta]))

    results = []
    for (coarse, a), (fine, b) in pairwise(differences):
        cosine = math.fsum(x * y for x, y in zip(a, b, strict=True))
        results.append(
            {
                "order": math.log2(coarse) - math.log2(fine),
                "cosine": max(-1.0, min(1.0, cosine)),
                "coarse_l2": coarse,
                "fine_l2": fine,
            }
        )
    return results


def verify_time_grid(
    times: Iterable[float], dt: float, end: float, *, atol: float = 1.0e-13
) -> float:
    """Check all internal times and return the largest regular step error.

    Both each timestamp and each step must match the nominal grid within
    absolute tolerance. A single roundoff correction up to the endpoint is
    allowed after the last regular step and excluded from the returned error.
    """
    t = _vector(times, "times")
    dt, end, atol = _real(dt, "dt"), _real(end, "end"), _real(atol, "atol")
    if dt <= 0 or end <= 0 or atol < 0 or 2 * atol >= dt:
        raise ValueError("Expected positive dt and end with 0 <= atol < dt/2")
    if len(t) < 2 or abs(t[-1] - end) > atol:
        raise ValueError("Time grid must include both start and end")
    if len(t) >= 3 and 0 < end - t[-2] <= atol and 0 < t[-1] - t[-2] <= atol:
        t.pop()
    if abs((len(t) - 1) * dt - end) > atol:
        raise ValueError("Time grid does not span the expected number of fixed steps")
    for i, time in enumerate(t):
        if abs(time - i * dt) > atol:
            raise ValueError(f"Time at index {i} deviates from {i} * dt")
    max_error = max(abs((b - a) - dt) for a, b in pairwise(t))
    if max_error > atol:
        raise ValueError(f"Maximum step error {max_error} exceeds {atol}")
    return max_error
