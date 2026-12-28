"""Compare a transient segment with a continuous solution on the same output grid."""

from __future__ import annotations

import math


def _finite(value: object, field: str) -> float:
    if type(value) not in (int, float) or not -math.inf < value < math.inf:
        raise ValueError(f"{field} must be a finite number")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"{field} is outside the floating-point range") from exc


def evaluate_reference(
    values: list[float],
    reference: list[float],
    times: list[float],
    *,
    offset: int,
    restart: bool,
    max_abs_error: float,
    max_first_new_error: float | None = None,
    first_new_frame: int | None = None,
) -> dict:
    """Use the full reference grid and a zero-based offset into it, without interpolation.

    The caller must verify the solver's output grid. Frames are one-based within
    the segment. A restart includes the shared frame, so frame 2 is the first
    new time. For cumulative replay the caller supplies the one-based frame
    after the previous target. The error sign is segment minus reference.
    """
    if not all(isinstance(row, list) and row for row in (values, reference, times)):
        raise ValueError("values, reference and times must be nonempty lists")
    if len(reference) != len(times):
        raise ValueError("Reference values must cover the full time grid")
    if type(offset) is not int or offset < 0 or offset + len(values) > len(times):
        raise ValueError("Segment falls outside the reference grid")
    if type(restart) is not bool or (restart and len(values) < 2):
        raise ValueError("restart must be boolean and a restart must include a new frame")
    if restart:
        first_new_frame = 2
    if first_new_frame is not None and (
        type(first_new_frame) is not int or not 2 <= first_new_frame <= len(values)
    ):
        raise ValueError("First new frame falls outside the segment")
    limit = _finite(max_abs_error, "max_abs_error")
    first_limit = (
        None if max_first_new_error is None else _finite(max_first_new_error, "max_first_new_error")
    )
    if limit < 0 or (first_limit is not None and first_limit < 0):
        raise ValueError("Reference tolerances must be nonnegative")

    previous = -math.inf
    peak = 0.0
    for t, ref in zip(times, reference, strict=True):
        t = _finite(t, "time")
        if t <= previous:
            raise ValueError("Reference times must be strictly increasing")
        previous = t
        peak = max(peak, abs(_finite(ref, "reference")))

    failures = {}
    worst = -1.0
    worst_frame = None
    worst_time = first_error = first_time = None
    for frame, value in enumerate(values, start=1):
        index = offset + frame - 1
        t = float(times[index])
        delta = _finite(_finite(value, "value") - float(reference[index]), "signed error")
        error = abs(delta)
        if error > worst:
            worst, worst_frame, worst_time = error, frame, t
        if error > limit and "max_abs_error" not in failures:
            failures["max_abs_error"] = dict(
                reason="max_abs_error",
                frame=frame,
                value=error,
                limit=limit,
                signed_error=delta,
                time_s=t,
            )
        if frame == first_new_frame:
            first_error, first_time = delta, t
            if first_limit is not None and error > first_limit:
                failures["max_first_new_error"] = dict(
                    reason="max_first_new_error",
                    frame=frame,
                    value=error,
                    limit=first_limit,
                    signed_error=delta,
                    time_s=t,
                )
    fraction = _finite(worst / peak, "peak error fraction") if peak else None
    return {
        "passed": not failures,
        "failures": list(failures.values()),
        "max_abs_error": worst,
        "max_abs_error_frame": worst_frame,
        "max_abs_error_time_s": worst_time,
        "worst_value": values[worst_frame - 1],
        "worst_reference_value": reference[offset + worst_frame - 1],
        "first_new_signed_error": first_error,
        "first_new_time_s": first_time,
        "first_new_value": values[first_new_frame - 1] if first_new_frame else None,
        "first_new_reference_value": reference[offset + first_new_frame - 1] if first_new_frame else None,
        "peak_reference": peak,
        "max_error_fraction_of_peak": fraction,
    }
