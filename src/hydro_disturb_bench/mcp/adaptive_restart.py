"""Bounded BDF startup trials at a checkpoint, guided by measured reference errors."""

from __future__ import annotations

import math

_REQUIRED = {"refinement", "window_s"}
_TRANSITION = {"first_interval_factor", "second_interval_factor"}
RESTART_FIELDS = (
    "bdf_restart_refinement",
    "bdf_restart_window_s",
    "restart_max_step_s",
    "restart_until_s",
    "first_interval_factor",
    "second_interval_factor",
)


def refine_restarts(plan: list[dict], factor: int | None, window_s: float | None = None) -> None:
    """Preserve explicit physical durations when recovery tightens the global step cap."""
    if window_s is not None and (
        factor is None or type(window_s) not in (int, float) or not 0 < window_s < math.inf
    ):
        raise ValueError("bdf_restart_window_s requires refinement and a finite positive duration")
    if factor is None:
        return
    if type(factor) is not int or factor < 2:
        raise ValueError("bdf_restart_refinement must be an integer of at least 2")
    seeded = [s for s in plan if s.get("seed") and "times" in s]
    if not seeded or any("max_step_s" not in s for s in seeded):
        raise ValueError(
            "bdf_restart_refinement requires bdf_steps_per_interval and a pending restart from a checkpoint"
        )
    for stage in seeded:
        start = stage["times"][0]
        cap = stage["max_step_s"]
        try:
            refined = cap / factor
            until = start + (cap if window_s is None else float(window_s))
        except OverflowError as exc:
            raise ValueError("Restart refinement or window is too large") from exc
        if not (0 < refined < cap and start + refined > start and math.isfinite(until)):
            raise ValueError("Refined BDF step is too small to advance time at this checkpoint")
        if window_s is not None:
            first = stage["times"][1]
            # A full decimal interval can round past its endpoint (e.g. 0.1 + 0.2).
            if window_s < refined or (
                until > first and not math.isclose(window_s, first - start, rel_tol=1e-14)
            ):
                raise ValueError(
                    "bdf_restart_window_s must cover at least one refined step "
                    "and end by the first new output of every pending restart"
                )
            until = min(until, first)
            stage["bdf_restart_window_s"] = float(window_s)
        stage.update(
            bdf_restart_refinement=factor, restart_max_step_s=refined, restart_until_s=until
        )


def configure_candidates(plan, checks, candidates, *, factor, window):
    """Validate every candidate against every pending interval before any work starts."""
    if candidates is None:
        return
    if factor is not None or window is not None:
        raise ValueError("Choose bdf_restart_candidates or a fixed refinement and window")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 6:
        raise ValueError("bdf_restart_candidates requires 1 to 6 bounded trials")
    if not any("max_first_new_error" in c for c in checks):
        raise ValueError(
            "Adaptive BDF trials require a continuous reference and max_first_new_error"
        )
    pending = [s for s in plan if s.get("seed") and "times" in s]
    if not pending or any("max_step_s" not in s for s in pending):
        raise ValueError("Adaptive BDF trials require a pending bounded transient restart")
    for stage in pending:
        choices = []
        for index, option in enumerate(candidates):
            if (
                not isinstance(option, dict)
                or not _REQUIRED <= set(option) <= _REQUIRED | _TRANSITION
            ):
                raise ValueError(
                    "Each trial needs refinement, window_s and optional interval factors"
                )
            if option["refinement"] is None or option["window_s"] is None:
                raise ValueError("Missing refinement or window_s")
            if option in candidates[:index]:
                raise ValueError("Duplicate BDF restart candidate")
            item = {"times": stage["times"], "seed": True, "max_step_s": stage["max_step_s"]}
            refine_restarts([item], option["refinement"], option["window_s"])
            for key in _TRANSITION.intersection(option):
                scale = option[key]
                if not (type(scale) in (int, float) and 1 < scale <= option["refinement"]):
                    raise ValueError(f"{key} must exceed 1 and not exceed refinement")
                if key == "first_interval_factor" and item["restart_until_s"] >= stage["times"][1]:
                    raise ValueError("First interval must extend past the initial window")
                if key == "second_interval_factor" and len(stage["times"]) < 3:
                    # Last remainder can contain just one new frame.
                    continue
                item[key] = float(scale)
            choice = {k: item[k] for k in RESTART_FIELDS if k in item}
            # A short last segment can collapse otherwise distinct second-interval caps.
            if choice not in choices:
                choices.append(choice)
        for key in RESTART_FIELDS:
            stage.pop(key, None)
        stage["restart_choices"] = choices


def retryable(quality: dict) -> bool:
    """Only new-frame reference mismatches justify retrying the same verified input."""
    reasons = [failure for metric in quality["checks"] for failure in metric["failures"]]
    return bool(reasons) and all(
        f.get("reason") in ("max_first_new_error", "max_abs_error") and f.get("frame", 0) > 1
        for f in reasons
    )


def trial_record(stage, record, quality, digest):
    result = dict(
        refinement=stage["bdf_restart_refinement"],
        window_s=stage["bdf_restart_window_s"],
        input_sha256=digest,
        passed=quality["passed"],
        logged_steps=record.get("logged_steps"),
        peak_working_set_bytes=record.get("peak_working_set_bytes"),
    )
    result.update({k: stage[k] for k in _TRANSITION if k in stage})
    result["errors"] = [
        dict(
            name=item["name"],
            first_new_signed_error=item["reference"]["first_new_signed_error"],
            max_abs_error=item["reference"]["max_abs_error"],
            max_abs_error_time_s=item["reference"]["max_abs_error_time_s"],
        )
        for item in quality["checks"]
        if "reference" in item
    ]
    return result


def step_expression(stage):
    """Initial fine steps, then optional caps until the next two requested frames."""
    fallback = f"{stage['max_step_s']}[s]"
    for i, key in ((2, "second_interval_factor"), (1, "first_interval_factor")):
        if key in stage or (i == 1 and "second_interval_factor" in stage):
            cap = stage["max_step_s"] / stage.get(key, 1)
            fallback = f"if(t<{stage['times'][i]}[s],{cap}[s],{fallback})"
    return f"if(t<{stage['restart_until_s']}[s],{stage['restart_max_step_s']}[s],{fallback})"
