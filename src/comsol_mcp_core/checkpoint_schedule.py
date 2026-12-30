"""Explicit transient checkpoints split an existing grid without inserting any output."""

from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_left
from collections.abc import Iterator

from .errors import ModelValidationError

KEY = "checkpoint_times_s"
PIN = "checkpoint_schedule_sha256"


def _indices(times: list[float], cuts: list[float]) -> Iterator[int]:
    if not isinstance(cuts, list) or not 1 <= len(cuts) <= len(times) - 2:
        raise ValueError(f"{KEY} must be a nonempty list of internal output times")
    start = 0
    for t in cuts:
        if type(t) not in (int, float) or not -math.inf < t < math.inf:
            raise ValueError(f"{KEY} must contain finite numbers")
        index = bisect_left(times, t, lo=start + 1)
        if index >= len(times) - 1 or times[index] != t:
            raise ValueError(f"{KEY} must be strictly increasing internal members of time_points_s")
        yield index
        start = index


def segments(times: list[float], every: int | None, cuts: list[float] | None) -> Iterator[list[float]]:
    """Both copies of a boundary come from the original grid, including decimal values."""
    if cuts is None:
        stride = 20 if every is None else every
        indices = range(stride, len(times) - 1, stride)
    else:
        if every is not None:
            raise ValueError(f"Choose {KEY} or checkpoint_every")
        indices = _indices(times, cuts)
    start = 0
    for end in indices:
        yield times[start : end + 1]
        start = end
    yield times[start:]


def digest(times: list[float], cuts: list[float], mode: str) -> str:
    serialized = json.dumps([mode, times, cuts], allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def verify(job: dict) -> None:
    """Bind future restart boundaries too, even before the first segment is accepted."""
    plan = job["plan"]
    if KEY not in job and PIN not in job and not any(PIN in stage for stage in plan):
        return
    try:
        cuts = job[KEY]
        transient = [s for s in plan if "times" in s]
        mode = transient[0]["transient_mode"]
        points = [transient[0]["times"][0]] + [v for s in transient for v in s["times"][1:]]
        if (
            mode not in ("restart", "replay")
            or plan[-len(transient) :] != transient
            or any(PIN in s for s in plan if "times" not in s)
            or not all(type(t) in (int, float) and -math.inf < t < math.inf for t in points)
            or any(a >= b for a, b in zip(points, points[1:]))
        ):
            raise ValueError
        expected = digest(points, cuts, mode)
        if PIN in job and job[PIN] != expected:
            raise ValueError
        for i, (s, part) in enumerate(zip(transient, segments(points, None, cuts), strict=True)):
            if (
                not isinstance(s["times"], list)
                or type(s["times"][0]) not in (int, float)
                or s[PIN] != expected
                or s["times"] != part
                or s["transient_mode"] != mode
                or s["seed"] is not (i > 0 and mode == "restart")
            ):
                raise ValueError
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
        raise ModelValidationError(
            "Explicit checkpoint schedule differs from the time grid or solve plan"
        ) from exc
