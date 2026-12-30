"""Estimate solve memory from peak resident bytes of comparable completed runs."""

from __future__ import annotations

import math
from decimal import ROUND_CEILING, Decimal, DecimalException, localcontext
from fractions import Fraction
from typing import Any

_LIMIT = 2**63
_PROFILE_KEYS = {"samples", "target_dofs", "safety_factor", "exponent", "calibration"}


def _count(value: Any, name: str) -> int:
    if type(value) is not int or not 0 < value < _LIMIT:
        raise ValueError(f"memory_profile.{name} must be a positive signed 64-bit integer")
    return value


def _factor(value: Any, name: str) -> float | int:
    minimum = 1 if name == "safety_factor" else 0
    if type(value) not in (int, float) or not minimum <= value < _LIMIT or value == 0:
        bound = "at least 1" if minimum else "positive"
        raise ValueError(f"memory_profile.{name} must be finite, {bound} and below 2**63")
    return value


def _project(peak: int, target: int, reference: int, exponent: float | int) -> int:
    # An intermediate rounded ratio can push an exact integer result up by a
    # byte (e.g. 3 * (5/3)). Keep small integer powers rational throughout.
    if exponent <= 16 and int(exponent) == exponent:
        n = int(exponent)
        numerator, denominator = peak * target**n, reference**n
        return _count((numerator + denominator - 1) // denominator, "estimated_peak_bytes")
    # Limit the cost of user-selected exponents and check before converting to int.
    with localcontext() as ctx:
        ctx.prec = 60
        try:
            scale = Decimal(target) / Decimal(reference)
            projected = Decimal(peak) * scale ** Decimal(str(exponent))
        except DecimalException as exc:
            raise ValueError("memory_profile projection exceeds signed 64-bit bytes") from exc
        if projected > _LIMIT - 1:
            raise ValueError("memory_profile projection exceeds signed 64-bit bytes")
        return max(peak, int(projected.to_integral_value(rounding=ROUND_CEILING)))


def _fit_fixed_cost(peaks: dict[int, int], target: int) -> dict[str, Any] | None:
    """Advisory fit for runs dominated by a fixed process footprint.

    Fit one value per distinct size with least squares. Use integer sums to
    avoid cancellation. The intercept includes all fixed costs, not only Java.
    """
    n = len(peaks)
    sx, sy = sum(peaks), sum(peaks.values())
    den = n * sum(x * x for x in peaks) - sx * sx
    slope = n * sum(x * y for x, y in peaks.items()) - sx * sy
    intercept = sy * den - slope * sx
    if den <= 0 or slope <= 0 or intercept <= 0:
        return None
    divisor = n * den
    predicted = (intercept + n * slope * target + divisor - 1) // divisor
    if predicted >= _LIMIT:
        return None
    residual = max(
        abs(intercept + n * slope * x - y * divisor) / (y * divisor) for x, y in peaks.items()
    )
    return {
        "method": "affine",
        "advisory_only": True,
        "estimated_peak_bytes": max(max(peaks.values()), predicted),
        "intercept_bytes": (intercept + divisor // 2) // divisor,
        "bytes_per_dof": slope / den,
        "max_fit_error_pct": 100 * residual,
    }


def _direct_3d_fit(
    peaks: dict[int, int], samples: list[dict[str, int]], target: int
) -> dict[str, Any] | None:
    """Compare fixed overhead plus DOFs ** (4/3) against the affine scenario.

    Keep one maximum per size for the comparison. Estimate repeat scatter
    separately around per-size means so it is not applied to maxima twice.
    """
    # Fixed-point coordinates preserve nearby large DOFs and exact cubes in
    # the integer regression. The exponent is an empirical scenario only.
    scale = 10**24
    with localcontext() as ctx:
        ctx.prec = 60
        power = Decimal(4) / 3
        x = {d: round(Decimal(d) ** power * scale) for d in (*peaks, target)}
    fit = _fit_fixed_cost({x[d]: p for d, p in peaks.items()}, x[target])
    if fit is None:
        return None
    fit["method"] = "fixed_plus_power"
    fit["growth_exponent"] = 4 / 3
    fit["growth_coefficient"] = fit.pop("bytes_per_dof") * scale

    groups: dict[int, list[int]] = {}
    for row in samples:
        groups.setdefault(row["dofs"], []).append(row["peak_bytes"])
    repeats = [d for d, values in groups.items() if len(values) > 1]
    fit.update(
        repeated_dof_count=len(repeats),
        max_repeat_spread_pct=None,
        max_peak_over_mean_pct=None,
        typical_peak_bytes=fit["estimated_peak_bytes"],
        repeat_adjusted_peak_bytes=None,
    )
    if not repeats:
        return fit
    means = {d: Fraction(sum(values), len(values)) for d, values in groups.items()}
    spread = max(Fraction(peaks[d], min(groups[d])) for d in repeats)
    uplift = max(peaks[d] / means[d] for d in repeats)
    fit["max_repeat_spread_pct"] = float(100 * (spread - 1))
    fit["max_peak_over_mean_pct"] = float(100 * (uplift - 1))
    typical = _fit_fixed_cost({x[d]: math.ceil(m) for d, m in means.items()}, x[target])
    fit["typical_peak_bytes"] = typical["estimated_peak_bytes"] if typical else None
    if typical:
        adjusted = max(
            fit["estimated_peak_bytes"], math.ceil(typical["estimated_peak_bytes"] * uplift)
        )
        if adjusted < _LIMIT:
            fit["repeat_adjusted_peak_bytes"] = adjusted
    return fit


def _transient_fit(
    cells: dict[tuple[int, int], list[int]], steps: int, stored: int
) -> dict[str, Any]:
    """Bilinear interpolation within a measured step-by-output rectangle.

    Use the closest adjacent levels, choosing the preceding interval on an
    interior grid line. Give each combination equal weight in the contrasts.
    """

    def bracket(axis: int, target: int) -> tuple[int, int]:
        levels = sorted({key[axis] for key in cells})
        if len(levels) < 2 or not levels[0] <= target <= levels[-1]:
            raise ValueError(
                "memory_profile transient calibration needs two or more levels on each "
                "axis and targets inside the measured ranges"
            )
        high = next(i for i in range(1, len(levels)) if levels[i] >= target)
        return levels[high - 1], levels[high]

    s0, s1 = bracket(0, steps)
    f0, f1 = bracket(1, stored)
    # First vary the number of steps, then the number of stored solutions.
    keys = [(s0, f0), (s1, f0), (s0, f1), (s1, f1)]
    if not all(k in cells for k in keys):
        raise ValueError("memory_profile needs measurements at all four surrounding combinations")
    groups = [cells[k] for k in keys]
    means = [Fraction(sum(group), len(group)) for group in groups]
    a, b, c, d = means
    x = Fraction(steps - s0, s1 - s0)
    y = Fraction(stored - f0, f1 - f0)
    weights = [(1 - x) * (1 - y), x * (1 - y), (1 - x) * y, x * y]

    def interpolate(values: list[Fraction] | list[int]) -> int:
        return math.ceil(sum(w * v for w, v in zip(weights, values, strict=True)))

    repeated = [group for group in groups if len(group) > 1]
    return {
        "method": "bilinear",
        "advisory_only": True,
        "target_steps": steps,
        "target_stored_solutions": stored,
        "step_range": [s0, s1],
        "stored_solution_range": [f0, f1],
        "estimated_peak_bytes": interpolate([max(group) for group in groups]),
        "mean_peak_bytes": interpolate(means),
        "step_effect_bytes": float(((b - a) + (d - c)) / 2),
        "storage_effect_bytes": float(((c - a) + (d - b)) / 2),
        "interaction_bytes": float((d - c) - (b - a)),
        "repeated_group_count": len(repeated),
        "max_repeat_range_bytes": max((max(v) - min(v) for v in repeated), default=None),
    }


def estimate_peak_memory(memory_profile: dict[str, Any]) -> dict[str, Any]:
    """Return a planning estimate, with all sizes in bytes.

    Supply samples of measured peak_bytes for the same physics, solver, time
    storage and parallelism, except for the two axes in transient calibration.
    With target_dofs, every sample needs dofs. Without
    it, assume a repeat of the recorded workload. Extrapolation is a power-law
    scenario, never an upper bound. No file sizes enter the projection.
    """
    if not isinstance(memory_profile, dict):
        raise ValueError("memory_profile must be an object")
    transient = memory_profile.get("calibration") == "transient"
    if transient:
        allowed = (_PROFILE_KEYS - {"exponent"}) | {"target_steps", "target_stored_solutions"}
        if memory_profile.keys() - allowed:
            raise ValueError(
                "memory_profile transient calibration does not accept exponent or extra keys"
            )
        steps = _count(memory_profile.get("target_steps"), "target_steps")
        stored = _count(memory_profile.get("target_stored_solutions"), "target_stored_solutions")
    elif memory_profile.keys() - _PROFILE_KEYS:
        raise ValueError(
            "memory_profile must contain only samples, target_dofs, safety_factor, exponent "
            "and calibration"
        )
    elif "calibration" in memory_profile and memory_profile["calibration"] != "direct_3d":
        raise ValueError("memory_profile.calibration must be direct_3d or transient")
    samples = memory_profile.get("samples")
    if not isinstance(samples, list) or not samples:
        raise ValueError("memory_profile.samples must be a nonempty list")
    target = None
    if transient or "target_dofs" in memory_profile:
        target = _count(memory_profile.get("target_dofs"), "target_dofs")
    factor = _factor(memory_profile.get("safety_factor", 1.25), "safety_factor")
    exponent = None
    if "exponent" in memory_profile:
        exponent = _factor(memory_profile["exponent"], "exponent")
        if target is None:
            raise ValueError("memory_profile.exponent requires target_dofs")

    peaks: dict[int, int] = {}
    cells: dict[tuple[int, int], list[int]] = {}
    sample_keys = {"peak_bytes", "dofs"}
    if transient:
        sample_keys.update({"accepted_steps", "stored_solutions"})
    maximum = 0
    for i, row in enumerate(samples):
        if not isinstance(row, dict) or row.keys() - sample_keys:
            raise ValueError(
                f"memory_profile.samples[{i}] must be an object with fields from {sorted(sample_keys)}"
            )
        peak = _count(row.get("peak_bytes"), f"samples[{i}].peak_bytes")
        maximum = max(maximum, peak)
        if target is not None or "dofs" in row:
            dofs = _count(row.get("dofs"), f"samples[{i}].dofs")
            peaks[dofs] = max(peaks.get(dofs, 0), peak)
            if transient:
                if dofs != target:
                    raise ValueError("memory_profile transient samples must match target_dofs")
                key = (
                    _count(row.get("accepted_steps"), f"samples[{i}].accepted_steps"),
                    _count(row.get("stored_solutions"), f"samples[{i}].stored_solutions"),
                )
                cells.setdefault(key, []).append(peak)

    warnings: list[str] = []
    if not transient:
        warnings.append(
            "Use comparable measured peaks with the same solver, physics, parallelism and stored "
            "outputs. The estimate cannot guarantee that a solve fits in RAM."
        )
    reference = None
    calibration = None
    sizes = sorted(peaks)
    if any(peaks[b] < peaks[a] for a, b in zip(sizes, sizes[1:])):
        warnings.append(
            "Peak memory decreased at a larger size. Repeat measurements to check noise."
        )
    baseline = estimated = maximum
    method = "observed_max"
    source = None
    if target is None:
        warnings.append(
            "No target DOFs supplied. Reusing the largest measured peak without scaling."
        )
    elif target <= max(peaks):
        # Use the next measured size without scaling down fixed solver overhead.
        reference = min(size for size in peaks if size >= target)
        baseline = estimated = max(p for size, p in peaks.items() if size <= reference)
        method = "observed_envelope"
        if target != reference:
            warnings.append("No exact DOF match. Using the envelope up to the next measured size.")
        if exponent is not None:
            warnings.append("Exponent only applies above the largest measured DOF count.")
            exponent = None
    else:
        method = "power_law"
        reference = max(peaks)
        low = min(peaks)
        if exponent is not None:
            source = "provided"
        elif low == reference:
            source = "assumed"
            exponent = 2.0
            warnings.append("Only one DOF scale. Quadratic growth is a planning assumption.")
        else:
            source = "measured"
            # log1p keeps a narrow DOF span from rounding to a zero denominator.
            slope = math.log1p((maximum - peaks[low]) / peaks[low]) / math.log1p(
                (reference - low) / low
            )
            exponent = max(1.0, slope)
            if maximum * low < peaks[low] * reference:
                source = "linear_floor"
                warnings.append("Measured growth is sublinear. Assuming at least linear growth.")
                calibration = _fit_fixed_cost(peaks, target)
                if calibration is None:
                    warnings.append("No positive fixed cost and growth rate could be fitted.")
                else:
                    warnings.append(
                        "The fixed-cost fit is advisory. Admission still uses the conservative estimate."
                    )
                    if len(peaks) == 2:
                        warnings.append("Two points determine a line. Validate on another mesh.")
            if 4 * reference < 5 * low:
                warnings.append(
                    "The measured DOF span is narrow. The fitted exponent is sensitive to noise."
                )
        warnings.append("Target DOFs exceed the measured range. This is an extrapolation.")
        if target > 2 * reference:
            warnings.append(
                "Target exceeds twice the largest sample. Measure a closer size before sizing RAM."
            )
        estimated = _project(maximum, target, reference, exponent)
    with localcontext() as ctx:
        ctx.prec = 60
        recommended = int(
            (Decimal(estimated) * Decimal(str(factor))).to_integral_value(rounding=ROUND_CEILING)
        )
    _count(recommended, "recommended_available_bytes")
    peak_source = max(
        (x for x in sizes if peaks[x] == baseline and (reference is None or x <= reference)),
        default=None,
    )
    result: dict[str, Any] = {
        "method": method,
        "sample_count": len(samples),
        "distinct_dof_count": len(peaks),
        "reference_peak_dofs": peak_source,
        "fixed_cost_fit": calibration,
        "target_dofs": target,
        "reference_dofs": reference,
        "reference_peak_bytes": baseline,
        "exponent": exponent,
        "exponent_source": source,
        "safety_factor": factor,
        "estimated_peak_bytes": estimated,
        "recommended_available_bytes": recommended,
        "warnings": warnings,
    }
    if transient:
        grid = _transient_fit(cells, steps, stored)
        result["transient_fit"] = grid
        warnings.append(
            "Vary only accepted steps and stored solutions on the same transient model. "
            "Use comparable solver settings and parallelism. Interpolation is advisory. "
            "Admission uses the largest measured peak with the configured safety factor."
        )
        if grid["repeated_group_count"] < 4:
            warnings.append("Repeat all four combinations to assess run-to-run scatter.")
        else:
            for field in ("step", "storage"):
                if abs(grid[field + "_effect_bytes"]) <= grid["max_repeat_range_bytes"]:
                    warnings.append(f"The {field} effect is within observed repeat scatter.")
    elif "calibration" in memory_profile:
        fit = None
        if target is not None and source in ("measured", "linear_floor"):
            fit = _direct_3d_fit(peaks, samples, target)
        result["direct_3d_fit"] = fit
        if fit is None:
            warnings.append(
                "Direct 3D fit needs extrapolation from multiple sizes, no exponent override "
                "and a positive intercept and growth rate within range."
            )
        else:
            warnings.append("The 4/3 growth scenario is empirical and advisory only.")
            if len(peaks) == 2 and calibration is None:
                warnings.append("Only two sizes. Validate on another mesh.")
            if not fit["repeated_dof_count"]:
                warnings.append("No repeated DOF size. Repeat scatter is unknown.")
            elif fit["repeat_adjusted_peak_bytes"] is None:
                warnings.append("Cannot project repeat scatter within the supported range.")
            elif fit["repeat_adjusted_peak_bytes"] > recommended:
                warnings.append(
                    "Repeat-adjusted peak exceeds the configured memory recommendation."
                )
    return result
