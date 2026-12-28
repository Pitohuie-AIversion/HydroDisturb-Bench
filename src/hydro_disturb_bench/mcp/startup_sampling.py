"""Insert observations after fixed BDF boundaries without moving the boundaries."""

from __future__ import annotations

import hashlib
import json
import math

from ..comsol_java.errors import ModelValidationError
from . import checkpoint_schedule, fixed_bdf

KEY = "bdf_startup_sampling"
SUMMARY = "startup_sampling_summary"
ORIGINAL = "startup_original_times"
PIN = "startup_sampling_sha256"
# A tiny request should never expand to an unbounded list in the MCP process.
MAX_ADDED = 100_000


def _digest(value) -> str:
    data = json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def _joined(parts: list[list[float]]) -> list[float]:
    return [parts[0][0]] + [t for part in parts for t in part[1:]]


def _fill(part: list[float], count: int, dt: float) -> list[float]:
    """Merge by integer step, retaining e.g. a caller's 0.3 instead of 3 * 0.1."""
    start = part[0]
    if fixed_bdf.steps(part, dt) < count:
        raise ValueError(f"{KEY}.steps exceeds the steps available after {start} s")
    result = [start]
    cursor = 1
    for step in range(1, count + 1):
        if round((part[cursor] - start) / dt) == step:
            result.append(part[cursor])
            cursor += 1
        else:
            result.append(start + step * dt)
    result.extend(part[cursor:])
    fixed_bdf.steps(result, dt)
    return result


def configure(plan: list[dict], request: dict | None) -> dict:
    """Split the original schedule first. Extra frames never trigger new checkpoints."""
    if request is None:
        return {}
    if not isinstance(request, dict) or request.keys() - {"steps", "after_s"}:
        raise ValueError(f"{KEY} expects steps and optional after_s")
    count = request.get("steps")
    if type(count) is not int or count < 1:
        raise ValueError(f"{KEY}.steps must be a positive integer")
    stages = [s for s in plan if "times" in s]
    if not stages or any("bdf_fixed_step_s" not in s for s in stages):
        raise ValueError(f"{KEY} requires bdf_fixed_step_s and a transient solver")
    dt = stages[0]["bdf_fixed_step_s"]
    mode = stages[0]["transient_mode"]
    parts = [s["times"] for s in stages]
    if mode not in ("restart", "replay") or any(
        s["bdf_fixed_step_s"] != dt
        or s.get(fixed_bdf.ORDER) != stages[0].get(fixed_bdf.ORDER)
        or s["transient_mode"] != mode
        or s["seed"] is not (i > 0 and mode == "restart")
        or not isinstance(part, list)
        or len(part) < 2
        or not all(type(t) in (int, float) and math.isfinite(t) for t in part)
        or (i and part[0] != parts[i - 1][-1])
        for i, (s, part) in enumerate(zip(stages, parts, strict=True))
    ):
        raise ValueError("Inconsistent fixed BDF sampling plan")
    original = _joined(parts)
    fixed_bdf.steps(original, dt)
    cuts = [p[0] for p in parts[1:]]
    anchors = request.get("after_s", cuts)
    if not isinstance(anchors, list) or not anchors:
        raise ValueError(f"{KEY}.after_s must list internal output times for a continuous run")
    if cuts and anchors != cuts:
        raise ValueError(f"{KEY}.after_s must match all original checkpoint boundaries")
    if count * len(anchors) > MAX_ADDED + len(original):
        raise ValueError(f"{KEY} can add at most {MAX_ADDED} frames")
    try:
        windows = list(checkpoint_schedule.segments(original, None, anchors))
    except ValueError as exc:
        raise ValueError(
            f"{KEY}.after_s must contain increasing, internal time_points_s values"
        ) from exc
    anchors = [w[0] for w in windows[1:]]
    expanded = [windows[0], *(_fill(w, count, dt) for w in windows[1:])]
    points = _joined(expanded)
    added = len(points) - len(original)
    if added > MAX_ADDED:
        raise ValueError(f"{KEY} can add at most {MAX_ADDED} frames")
    fixed_bdf.steps(points, dt)
    selected = expanded if cuts else [points]
    spec = dict(steps=count, after_s=anchors)
    binding = [spec, dt, mode, parts]
    if fixed_bdf.ORDER in stages[0]:
        binding.append({fixed_bdf.ORDER: fixed_bdf.order(stages[0])})
    pin = _digest(binding)
    summary = dict(
        original_frames=len(original),
        expanded_frames=len(points),
        added_frames=added,
        max_saved_frames_per_solve=len(points) if mode == "replay" else max(map(len, selected)),
        output_grid_sha256=_digest(points),
    )
    for s, times in zip(stages, selected, strict=True):
        s[ORIGINAL] = s["times"]
        s[PIN] = pin
        s["times"] = times
    return {KEY: spec, SUMMARY: summary}


def check_memory_target(sampling: dict, limits: dict) -> None:
    """Do not apply a sparse transient calibration to newly requested dense output."""
    profile = limits.get("memory_profile")
    if not sampling or not isinstance(profile, dict) or profile.get("calibration") != "transient":
        return
    summary = sampling[SUMMARY]
    target = profile.get("target_stored_solutions")
    required = summary["max_saved_frames_per_solve"]
    if summary["added_frames"] and (type(target) is not int or target < required):
        raise ValueError(
            f"{KEY} needs memory_profile.target_stored_solutions >= {required} "
            "to cover the largest dense solve, including the initial frame"
        )


def verify(job: dict) -> None:
    """Rebuild the grid from the original schedule, including uncommitted windows."""
    plan = job["plan"]
    if KEY not in job and SUMMARY not in job and not any(ORIGINAL in s or PIN in s for s in plan):
        return
    try:
        if any((ORIGINAL in s or PIN in s) and "times" not in s for s in plan):
            raise ValueError
        stages = [s for s in plan if "times" in s]
        draft = [dict(s, times=s[ORIGINAL]) for s in stages]
        expected = configure(draft, job[KEY])
        check_memory_target(expected, job.get("resource_limits", {}))
        if (
            not expected
            or _digest(expected) != _digest({KEY: job[KEY], SUMMARY: job[SUMMARY]})
            or any(
                s[PIN] != built[PIN] or _digest(s["times"]) != _digest(built["times"])
                for s, built in zip(stages, draft, strict=True)
            )
        ):
            raise ValueError
    except (ValueError, LookupError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ModelValidationError("Fixed BDF sampling differs from the submitted grid") from exc
