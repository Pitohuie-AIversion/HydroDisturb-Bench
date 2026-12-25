"""Validate and join offline restart histories with one shared frame per seam."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

_Array = NDArray[np.float64]


@dataclass(frozen=True)
class JoinedSeries:
    """Canonical times, retained frames, signed restart jumps and seam indices."""

    times: _Array
    values: _Array
    jumps: _Array
    indices: NDArray[np.intp]


def _array(raw: ArrayLike, name: str) -> _Array:
    try:
        a = np.asarray(raw)
        if a.dtype.kind not in "iuf" or not a.size:
            raise ValueError
        a = a.astype(np.float64, copy=False)
        if not np.isfinite(a).all():
            raise ValueError
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{name} must contain finite real samples") from exc
    return a


def _times(raw: ArrayLike, name: str) -> _Array:
    t = _array(raw, name)
    if t.ndim != 1 or t.size < 2 or np.any(t[1:] <= t[:-1]):
        raise ValueError(f"{name} must be a strictly increasing vector of at least two times")
    return t


def join_segments(
    expected_times: ArrayLike, segments: Iterable[tuple[ArrayLike, ArrayLike]]
) -> JoinedSeries:
    """Join contiguous time-first arrays, keeping the earlier value at each seam.

    Each segment must advance the clock and match its part of the physical
    output grid. Only roundoff is tolerated, capped by one quarter of the
    local spacing. The returned times use the canonical grid. For each shared
    index, jumps holds the new segment's first value minus the retained value.
    """
    grid = _times(expected_times, "expected_times")
    with np.errstate(over="ignore"):
        gaps = np.diff(grid)
    local = np.minimum(np.r_[gaps[0], gaps], np.r_[gaps, gaps[-1]])
    tol = np.minimum(0.25 * local, 1e-13 + 32 * np.finfo(float).eps * np.abs(grid))
    try:
        history = iter(segments)
    except TypeError as exc:
        raise ValueError("Expected an iterable of (times, data) pairs") from exc

    parts: list[_Array] = []
    jumps: list[_Array] = []
    indices: list[int] = []
    start = 0
    for i, item in enumerate(history):
        try:
            times, data = item
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Segment {i} must be a (times, data) pair") from exc
        t = _times(times, f"Segment {i} times")
        values = _array(data, f"Segment {i} data")
        if not values.ndim or values.shape[0] != t.size:
            raise ValueError(f"Segment {i} needs one data row per time")
        stop = start + t.size
        with np.errstate(over="ignore"):
            if stop > grid.size or np.any(np.abs(t - grid[start:stop]) > tol[start:stop]):
                raise ValueError(f"Segment {i} does not match the grid from index {start}")
        if parts:
            if values.shape[1:] != parts[0].shape[1:]:
                raise ValueError(f"Segment {i} changes the frame shape")
            with np.errstate(over="ignore"):
                jump = values[:1] - parts[-1][-1:]
            if not np.isfinite(jump).all():
                raise ValueError(f"Segment {i} jump exceeds float64 range")
            jumps.append(jump)
            indices.append(start)
            values = values[1:]
        parts.append(values)
        start = stop - 1
    if start != grid.size - 1:
        raise ValueError("Segments do not cover the entire expected grid")
    return JoinedSeries(
        times=grid.copy(),
        values=np.concatenate(parts),
        jumps=np.concatenate(jumps) if jumps else np.empty((0, *parts[0].shape[1:])),
        indices=np.asarray(indices, dtype=np.intp),
    )
