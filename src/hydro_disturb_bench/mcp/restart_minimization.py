"""Bounded selection of a restart using both first-frame and whole-segment errors."""

from __future__ import annotations

import math
from bisect import bisect_left
from fractions import Fraction

from . import restart_variables
from .restart_plan import SEARCH_KEYS

POLICY = "restart_minimization"
KEY = SEARCH_KEYS[POLICY]
INTERPOLATION = "restart_interpolation"


def target(stage: dict, checks: list[dict]) -> dict:
    """Use only the pinned limits, never extra thresholds from the candidate list."""
    policy = INTERPOLATION if INTERPOLATION in stage else POLICY
    key = SEARCH_KEYS[policy]
    name = stage[policy][key]
    matches = [c for c in checks if c.get("name") == name]
    if len(matches) != 1 or any(
        type(matches[0].get(k)) not in (float, int) or not 0 < matches[0][k] < math.inf
        for k in ("max_abs_error", "max_first_new_error")
    ):
        raise ValueError(f"{key} requires positive max_first_new_error and max_abs_error on the named metric")
    return matches[0]


def _errors(trial: dict, check: dict) -> tuple[float, float]:
    items = trial.get("errors")
    if not isinstance(items, list) or any(not isinstance(e, dict) for e in items):
        raise ValueError("Missing restart errors")
    matches = [e for e in items if e.get("name") == check["name"]]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous restart metric")
    first = matches[0].get("first_new_signed_error")
    peak = matches[0].get("max_abs_error")
    if type(first) is not float or type(peak) is not float or not abs(first) <= peak < math.inf:
        raise ValueError("Inconsistent restart errors")
    return first, peak


def _score(trial: dict, check: dict) -> tuple[Fraction, float, float, int]:
    first, peak = _errors(trial, check)
    # Use exact ratios of the measured floats. A finite error divided by a tiny
    # tolerance can overflow even when both measurements are perfectly valid.
    startup = Fraction(abs(first)) / Fraction(check["max_first_new_error"])
    overall = Fraction(peak) / Fraction(check["max_abs_error"])
    dominant = 0 if overall > startup or not startup else (1 if first > 0 else -1)
    return max(startup, overall), peak, abs(first), dominant


def winner(stage: dict, trials: list[dict], checks: list[dict]) -> int | None:
    """Return a 1-based index. No failed trial is eligible, even for a different metric."""
    check = target(stage, checks)
    eligible = [
        (*_score(t, check)[:3], i)
        for i, t in enumerate(trials, 1) if t["passed"] is True
    ]
    return min(eligible)[-1] if eligible else None


def midpoint(stage: dict, trials: list[dict], checks: list[dict]) -> dict | None:
    """Refine a change of limiting error (including opposite startup signs) first."""
    check = target(stage, checks)
    key = restart_variables.KEY
    samples = sorted((t[key], _score(t, check)) for t in trials)
    intervals = []
    for (left, a), (right, b) in zip(samples, samples[1:]):
        mid = left + (right - left) / 2
        if left < mid < right:
            # Prefer a switch, then the smaller worst endpoint, then the better
            # other endpoint. No interpolation of pressure or extrapolation.
            intervals.append((a[3] == b[3], max(a[0], b[0]), min(a[0], b[0]), right - left, mid))
    return {key: min(intervals)[-1]} if intervals else None


def interpolate(stage: dict, trials: list[dict], checks: list[dict]) -> dict | None:
    """Select a safeguarded secant step inside a measured sign change.

    Rank adjacent brackets by both endpoint errors, then width and time scale.
    Use exact ratios to keep the choice reproducible for extreme finite inputs.
    """
    check = target(stage, checks)
    key = restart_variables.KEY
    samples = sorted((t[key], _errors(t, check)[0], _score(t, check)[0]) for t in trials)
    brackets = []
    for (left, a, u), (right, b, v) in zip(samples, samples[1:]):
        if not (a < 0 < b or b < 0 < a):
            continue
        fraction = Fraction(abs(a)) / (Fraction(abs(a)) + Fraction(abs(b)))
        if not Fraction(1, 8) <= fraction <= Fraction(7, 8):
            fraction = Fraction(1, 2)
        width = Fraction(right) - Fraction(left)
        value = float(Fraction(left) + fraction * width)
        if not left < value < right:
            value = float(Fraction(left) + width / 2)
        if left < value < right:
            brackets.append((max(u, v), min(u, v), width, value))
    return {key: min(brackets)[-1]} if brackets else None


def consistent_decision(stage: dict, trials: list[dict], checks: list[dict], index: int) -> bool:
    """A committed search contains only passes and retryable reference mismatches."""
    compared = [c for c in checks if "max_abs_error" in c]
    times = stage["times"]
    for trial in trials:
        if not isinstance(trial, dict) or not isinstance(trial.get("errors"), list):
            return False
        seconds = trial.get(restart_variables.KEY)
        if (
            type(seconds) is not float or not 0 < seconds < math.inf
            or len(trial["errors"]) != len(compared)
            or (POLICY in stage and any(
                not isinstance(trial.get(key), str) or len(trial[key]) != 64
                for key in ("output_sha256", "series_sha256")
            ))
        ):
            return False
        passed = True
        for check in compared:
            first, peak = _errors(trial, check)
            # The first occurrence wins ties. A peak at the shared time over
            # the full-trace limit must have stopped the search immediately.
            at = next(e for e in trial["errors"] if e["name"] == check["name"]).get("max_abs_error_time_s")
            if type(at) not in (int, float) or not math.isfinite(at):
                return False
            pos = bisect_left(times, at)
            if (
                pos == len(times) or times[pos] != at
                or (pos == 0 and peak > check["max_abs_error"])
                or (pos == 1 and (peak == 0 or abs(first) != peak))
                or (pos > 1 and abs(first) >= peak)
            ):
                return False
            if abs(first) > check.get("max_first_new_error", math.inf) or peak > check["max_abs_error"]:
                passed = False
        if trial.get("passed") is not passed:
            return False
    if INTERPOLATION in stage:
        return index == len(trials) and trials[-1]["passed"] and not any(t["passed"] for t in trials[:-1])
    return winner(stage, trials, checks) == index
