"""Validate scalar acceptance criteria and assess ordered, stage-local result frames."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from ..comsol_java.errors import ModelValidationError

_DIMENSIONS = {
    prefix + entity: dim
    for prefix in ("Av", "Int", "Max", "Min")
    for dim, entity in enumerate(("Line", "Surface", "Volume"), start=1)
}
_METHODS = {"EvalGlobal", *_DIMENSIONS}
_SELECTIONS = ("component", "selection", "reference_selection")
_LIMITS = ("min", "max", "max_abs_step", "max_seam_gap", "max_abs_error", "max_first_new_error", "max_batch_change")
_FIELDS = {"name", "expression", "unit", "method", *_SELECTIONS, *_LIMITS}
_TAG = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_MAX_CHECKS = 16


def _number(value: Any) -> float | None:
    """Avoid bool coercion, overflow from JSON integers, and nonfinite JSON output."""
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def checks_digest(checks: list[dict]) -> str:
    """Pin the normalized metric definitions and limits before the worker starts."""
    try:
        data = json.dumps(checks, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ModelValidationError("Malformed quality checks") from exc
    return hashlib.sha256(data.encode()).hexdigest()


def consistent_summary(check: dict, item: dict, previous: dict | None) -> bool:
    """Recheck persisted scalar limits, including checkpoints predating report digests."""
    lo, hi, first, last = (_number(item.get(k)) for k in ("min", "max", "first", "last"))
    if None in (lo, hi, first, last):
        return False
    if not (
        check.get("min", -math.inf) <= lo <= first <= hi <= check.get("max", math.inf)
        and lo <= last <= hi
    ):
        return False
    if item["frames"] == 1:
        if lo != hi or "max_abs_step" in check or any(
            item.get(k) is not None for k in ("max_abs_step", "first_abs_step", "max_abs_step_frame")
        ):
            return False
    else:
        step = _number(item.get("max_abs_step"))
        if step is None or not 0 <= step <= check.get("max_abs_step", math.inf):
            return False
        if "max_abs_step_frame" in item:
            frame = item["max_abs_step_frame"]
            if type(frame) is not int or not 2 <= frame <= item["frames"]:
                return False
        if item["frames"] == 2 and (step != abs(last - first) or step != hi - lo):
            return False
        if "first_abs_step" in item:
            first_step = _number(item["first_abs_step"])
            if first_step is None or not 0 <= first_step <= step or (item["frames"] == 2 and first_step != step):
                return False
    if previous is None:
        return item.get("seam_gap") is None
    prior = _number(previous.get("last"))
    gap = _number(item.get("seam_gap"))
    return (
        prior is not None and gap is not None
        and gap == abs(first - prior) and gap <= check.get("max_seam_gap", math.inf)
    )


def _text(item: dict, key: str, limit: int) -> str:
    value = item.get(key)
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= limit
        or not value.isprintable()
        or not value.strip()
        or any(c in value for c in '"\\;{}')
    ):
        raise ValueError(
            f"quality_checks.{key} requires safe nonempty text (up to {limit} characters)"
        )
    return value.strip()


def spatial_dimension(method: str) -> int:
    """Geometric entity dimension for a validated evaluation method."""
    if method == "EvalGlobal":
        return -1
    return _DIMENSIONS[method]


def validate_checks(checks: list[dict] | None) -> list[dict]:
    """Return a fresh JSON-compatible list. Only omission disables acceptance checks."""
    if checks is None:
        return []
    if not isinstance(checks, list) or not 1 <= len(checks) <= _MAX_CHECKS:
        raise ValueError(f"quality_checks requires 1 to {_MAX_CHECKS} checks")
    names: set[str] = set()
    result = []
    for item in checks:
        if not isinstance(item, dict) or item.keys() - _FIELDS:
            raise ValueError("quality_checks requires objects with known fields")
        name = _text(item, "name", 64)
        if name.casefold() in names:
            raise ValueError(f"Duplicate quality_checks name {name}")
        names.add(name.casefold())
        method = item.get("method", "EvalGlobal")
        if not isinstance(method, str) or method not in _METHODS:
            raise ValueError("Unsupported quality_checks.method")
        check: dict[str, Any] = {
            "name": name,
            "expression": _text(item, "expression", 1024),
            "method": method,
        }
        if "unit" in item:
            check["unit"] = _text(item, "unit", 64)
        if method == "EvalGlobal":
            if any(k in item for k in _SELECTIONS):
                raise ValueError("EvalGlobal cannot take component or selection fields")
        else:
            for key in _SELECTIONS:
                if key == "reference_selection" and key not in item:
                    continue
                tag = item.get(key)
                if not isinstance(tag, str) or not _TAG.fullmatch(tag):
                    raise ValueError(f"quality_checks.{key} requires a valid COMSOL tag")
                check[key] = tag
            if check.get("reference_selection") == check["selection"]:
                raise ValueError("quality_checks.reference_selection must differ from selection")
        for key in _LIMITS:
            if key in item:
                value = _number(item[key])
                if value is None or (key not in ("min", "max") and value < 0):
                    raise ValueError(f"Invalid quality_checks.{key}")
                check[key] = value
        if check.get("min", -math.inf) > check.get("max", math.inf):
            raise ValueError("quality_checks.min must not exceed max")
        if "max_first_new_error" in check and "max_abs_error" not in check:
            raise ValueError("max_first_new_error requires max_abs_error")
        result.append(check)
    return result


def _assess_row(check: dict, values: list, prior: dict | None) -> dict:
    """Keep only the first occurrence per violation kind, even for long output grids."""
    failures: dict[str, dict] = {}

    def fail(reason: str, frame: int, value: float | None = None, limit: float | None = None):
        if reason not in failures:
            failures[reason] = dict(reason=reason, frame=frame, value=value, limit=limit)

    first = _number(values[0])
    gap = None
    if prior is not None:
        last = _number(prior.get("last"))
        if (
            prior.get("passed") is not True
            or last is None
            or prior.get("unit") != check.get("unit")
        ):
            fail("invalid_previous", 1)
        elif first is not None:
            gap = _number(abs(first - last))
            if gap is None:
                fail("nonfinite_seam_gap", 1)
            elif gap > check.get("max_seam_gap", math.inf):
                fail("max_seam_gap", 1, gap, check["max_seam_gap"])

    if len(values) < 2 and "max_abs_step" in check:
        fail("insufficient_frames", 1)
    low, high = math.inf, -math.inf
    finite_frames = 0
    previous = first_step = max_step = max_step_frame = None
    for frame, raw in enumerate(values, start=1):
        value = _number(raw)
        if value is None:
            fail("nonfinite", frame)
            previous = None  # Do not measure a jump over an invalid frame.
            continue
        finite_frames += 1
        low, high = min(low, value), max(high, value)
        if value < check.get("min", -math.inf):
            fail("below_min", frame, value, check["min"])
        if value > check.get("max", math.inf):
            fail("above_max", frame, value, check["max"])
        if previous is not None:
            delta = _number(abs(value - previous))
            if frame == 2:
                first_step = delta
            if delta is None:
                fail("nonfinite_step", frame)
            else:
                if max_step is None or delta > max_step:
                    max_step, max_step_frame = delta, frame
                if delta > check.get("max_abs_step", math.inf):
                    fail("max_abs_step", frame, delta, check["max_abs_step"])
        previous = value
    return {
        "name": check["name"],
        "unit": check.get("unit"),
        "passed": not failures,
        "frames": len(values),
        "finite_frames": finite_frames,
        "first": first,
        "last": previous,
        "min": low if finite_frames else None,
        "max": high if finite_frames else None,
        "first_abs_step": first_step,
        "max_abs_step": max_step,
        "max_abs_step_frame": max_step_frame,
        "seam_gap": gap,
        "failures": list(failures.values()),
    }


def assess(checks: list[dict], series: list[list[float]], previous: dict | None = None) -> dict:
    """Assess one row per check. Frame numbers start at 1 and include the shared frame.

    Pass the previous successful report only for a segment seeded at its last frame.
    The first new output is frame 2. The seam compares frame 1 to the previous last.
    """
    checks = validate_checks(checks)
    if not checks or not isinstance(series, list) or len(series) != len(checks):
        raise ValueError("Expected one result row for every quality check")
    if any(not isinstance(row, list) or not row or len(row) != len(series[0]) for row in series):
        raise ValueError("Quality result rows must be nonempty with matching frame counts")
    prior = {}
    if previous is not None:
        items = previous.get("checks") if isinstance(previous, dict) else None
        if not isinstance(items, list) or previous.get("passed") is not True:
            raise ValueError("Expected a successful previous quality report")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ValueError("Malformed previous quality report")
            prior[item["name"]] = item
        if len(items) != len(checks) or prior.keys() != {c["name"] for c in checks}:
            raise ValueError("Previous quality checks must match by name")
    rows = [
        _assess_row(check, values, prior.get(check["name"]))
        for check, values in zip(checks, series, strict=True)
    ]
    return {"passed": all(row["passed"] for row in rows), "checks": rows}
