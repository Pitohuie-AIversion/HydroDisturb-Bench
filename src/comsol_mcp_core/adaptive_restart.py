"""Bounded BDF startup trials at a checkpoint, guided by measured reference errors."""

from __future__ import annotations

import math
import re

from . import (
    fixed_bdf,
    restart_fields,
    restart_history,
    restart_minimization,
    restart_variables,
    startup_sampling,
)
from .errors import ModelValidationError
from .restart_plan import SEARCH_KEYS, trial_limit

_REQUIRED = {"refinement", "window_s"}
_TRANSITION = {"first_interval_factor", "second_interval_factor"}
_OPTIONAL = _TRANSITION | {"restart_initial_step_s", restart_variables.KEY}
RESTART_FIELDS = (
    "bdf_restart_refinement",
    "bdf_restart_window_s",
    "restart_max_step_s",
    "restart_until_s",
    "restart_initial_step_s",
    restart_variables.KEY,
    "first_interval_factor",
    "second_interval_factor",
)


def requested_initial_step(stage: dict) -> float:
    """Keep the continuous baseline intact when a restart trial changes its first step."""
    if "restart_initial_step_s" not in stage:
        return stage["initial_step_s"]
    dt = stage["restart_initial_step_s"]
    start = stage["times"][0]
    if (
        not stage.get("seed")
        or "bdf_fixed_step_s" in stage
        or type(dt) not in (int, float)
        or not 0 < dt <= stage["restart_max_step_s"]
        or not start < start + dt < math.inf
    ):
        raise ValueError(
            "restart_initial_step_s must advance the restart time and not exceed the refined step cap"
        )
    return float(dt)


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


def verify_fixed_choices(stage: dict, checks: list[dict], reference: str | None) -> None:
    """Recheck persisted trial plans before a worker can use them."""
    choices = stage["restart_choices"]
    if (
        not stage.get("seed")
        or stage.get("transient_mode") != "restart"
        or "times" not in stage
        or not reference
        or not any("max_first_new_error" in c and "max_abs_error" in c for c in checks)
        or stage.get("initial_step_s") != stage["bdf_fixed_step_s"]
        or any(
            k in stage
            for k in (*RESTART_FIELDS, "max_step_s", "bdf_steps_per_interval", "bdf_initial_step_s")
        )
        or not isinstance(choices, list)
        or not 1 <= len(choices) <= 6
        or any(
            not isinstance(c, dict) or set(c) != {restart_variables.KEY} or c in choices[:i]
            for i, c in enumerate(choices)
        )
    ):
        raise ModelValidationError("Invalid fixed BDF restart trial plan")


def validate_search(stage: dict, checks: list[dict]) -> None:
    """Restrict interval searches to a single scalar and otherwise identical settings."""
    enabled = [name for name in SEARCH_KEYS if name in stage]
    if not enabled:
        return
    if len(enabled) != 1:
        raise ValueError("Choose one restart search policy")
    name = enabled[0]
    minimize = name == restart_minimization.POLICY
    policy = stage[name]
    key = SEARCH_KEYS[name]
    choices = stage.get("restart_choices")
    if (
        not isinstance(policy, dict)
        or set(policy) != {key, "max_trials"}
        or type(policy["max_trials"]) is not int
        or not (0 if minimize else 1) <= policy["max_trials"] <= 4
        or not isinstance(policy[key], str)
        or not any(
            c.get("name") == policy[key]
            and "max_first_new_error" in c
            and "max_abs_error" in c
            for c in checks
        )
        or stage.get("seed") is not True
        or stage.get("transient_mode") != "restart"
        or not isinstance(choices, list)
        or not 2 <= len(choices) <= 6 - policy["max_trials"]
        or any(
            not isinstance(c, dict)
            or set(c) != {restart_variables.KEY}
            or type(c[restart_variables.KEY]) is not float
            or not 0 < c[restart_variables.KEY] < math.inf
            or c in choices[:i]
            for i, c in enumerate(choices)
        )
    ):
        raise ValueError(
            f"{key} requires a reference metric with both error limits, "
            "at least two distinct Variables-only trials and integer max_trials "
            "within the six-trial total"
        )
    if minimize or name == restart_minimization.INTERPOLATION:
        restart_minimization.target(stage, checks)


def next_choice(stage: dict, trials: list[dict], checks: list[dict] | None = None) -> dict | None:
    """Use only verified observations from this checkpoint and policy. Never extrapolate."""
    choices = stage["restart_choices"]
    if len(trials) < len(choices):
        return choices[len(trials)]
    if len(trials) >= trial_limit(stage):
        return None
    if restart_minimization.POLICY in stage:
        return restart_minimization.midpoint(stage, trials, checks or [])
    if restart_minimization.INTERPOLATION in stage:
        return restart_minimization.interpolate(stage, trials, checks or [])
    if "restart_bisection" not in stage:
        return None
    metric = stage["restart_bisection"]["bisect_first_new_error"]
    samples = []
    for trial in trials:
        seconds = trial.get(restart_variables.KEY)
        errors = trial.get("errors")
        if type(seconds) is not float or not 0 < seconds < math.inf or not isinstance(errors, list):
            return None
        values = [
            e.get("first_new_signed_error")
            for e in errors
            if isinstance(e, dict) and e.get("name") == metric
        ]
        if len(values) != 1 or type(values[0]) is not float or not 0 < abs(values[0]) < math.inf:
            return None
        samples.append((seconds, values[0]))
    samples.sort()
    brackets = []
    for (left, a), (right, b) in zip(samples, samples[1:]):
        if (a < 0) == (b < 0):
            continue
        mid = left + (right - left) / 2
        if left < mid < right:
            brackets.append((right - left, mid))
    return {restart_variables.KEY: min(brackets)[1]} if brackets else None


def _trial_plan(options: list, *, local: bool) -> tuple[list, str | None, dict | None]:
    """A local list is already scoped to one junction. It cannot select another one."""
    if not isinstance(options, list) or not 1 <= len(options) <= 7:
        raise ValueError("Each restart requires 1 to 6 trials and an optional search policy")
    if local and any(
        isinstance(raw, dict) and ("by_restart" in raw or restart_variables.INTERVAL_FACTORS in raw)
        for raw in options
    ):
        raise ValueError("Use a single interval factor per trial inside by_restart")
    tail = options[-1]
    policy_key = next(
        (name for name, key in SEARCH_KEYS.items() if isinstance(tail, dict) and key in tail),
        None,
    )
    trials = options[:-1] if policy_key else options
    if not 1 <= len(trials) <= 6:
        raise ValueError("bdf_restart_candidates requires 1 to 6 bounded trials")
    return trials, policy_key, tail if policy_key else None


def clear_candidates(stage: dict) -> None:
    stage.pop("restart_choices", None)
    for key in SEARCH_KEYS:
        stage.pop(key, None)


def configure_candidates(plan, checks, candidates, *, factor, window):
    """Validate every candidate against every pending interval before any work starts."""
    if candidates is None:
        return
    if factor is not None or window is not None:
        raise ValueError("Choose bdf_restart_candidates or a fixed refinement and window")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("bdf_restart_candidates requires 1 to 6 bounded trials")
    if not any("max_first_new_error" in c for c in checks):
        raise ValueError(
            "BDF trials require a continuous reference and max_first_new_error"
        )
    pending = [s for s in plan if s.get("seed") and "times" in s]
    if not pending or any("max_step_s" not in s and "bdf_fixed_step_s" not in s for s in pending):
        raise ValueError("BDF trials require a pending bounded or fixed transient restart")
    local = isinstance(candidates[0], dict) and "by_restart" in candidates[0]
    if local:
        lists = candidates[0]["by_restart"]
        if (
            len(candidates) != 1
            or len(candidates[0]) != 1
            or not isinstance(lists, list)
            or len(lists) != len(pending)
        ):
            raise ValueError(
                f"by_restart must be the only item and contain {len(pending)} pending trial lists"
            )
    else:
        lists = [candidates] * len(pending)
    for index, stage in enumerate(pending):
        trials, policy_key, policy = _trial_plan(lists[index], local=local)
        choices = []
        resolved = []
        for raw in trials:
            option = (
                restart_variables.resolve(
                    raw,
                    stage.get(startup_sampling.ORIGINAL, stage["times"]),
                    index=index,
                    count=len(pending),
                )
                if isinstance(raw, dict)
                else raw
            )
            if (
                not isinstance(option, dict)
                or (
                    set(option) != {restart_variables.KEY}
                    and not _REQUIRED <= set(option) <= _REQUIRED | _OPTIONAL
                )
            ):
                raise ValueError(
                    "Each trial needs refinement and window_s, or restart_variables_timestep_s alone"
                )
            if option in resolved:
                raise ValueError("Duplicate BDF restart candidate")
            resolved.append(option)
            if "bdf_fixed_step_s" in stage:
                if set(option) != {restart_variables.KEY}:
                    raise ValueError("Fixed BDF trials allow only restart_variables_timestep_s")
                choice = {restart_variables.KEY: restart_variables.validate(option[restart_variables.KEY])}
                if choice in choices:
                    raise ValueError("Duplicate BDF restart candidate after conversion to seconds")
                choices.append(choice)
                continue
            item = {"times": stage["times"], "seed": True, "max_step_s": stage["max_step_s"]}
            if "refinement" in option:
                if option["refinement"] is None or option["window_s"] is None:
                    raise ValueError("Missing refinement or window_s")
                refine_restarts([item], option["refinement"], option["window_s"])
            if restart_variables.KEY in option:
                item[restart_variables.KEY] = restart_variables.validate(option[restart_variables.KEY])
            if "restart_initial_step_s" in option:
                item["restart_initial_step_s"] = option["restart_initial_step_s"]
                item["restart_initial_step_s"] = requested_initial_step(item)
            for key in _TRANSITION.intersection(option):
                scale = option[key]
                if not (type(scale) in (int, float) and 1 < scale <= option["refinement"]):
                    raise ValueError(f"{key} must exceed 1 and not exceed refinement")
                if key == "first_interval_factor" and item["restart_until_s"] >= stage["times"][1]:
                    raise ValueError("First interval must extend past the initial window")
                if key == "second_interval_factor" and len(stage["times"]) < 3:
                    continue
                item[key] = float(scale)
            choice = {k: item[k] for k in RESTART_FIELDS if k in item}
            if choice not in choices:
                choices.append(choice)
        for key in RESTART_FIELDS:
            stage.pop(key, None)
        clear_candidates(stage)
        stage["restart_choices"] = choices
        if policy is not None:
            stage[policy_key] = policy.copy()
            validate_search(stage, checks)


def verify_adaptive_choices(stage: dict, checks: list[dict], reference: str | None) -> None:
    """Recompute derived limits from the recorded refinement and physical window."""
    if (
        stage.get("seed") is not True
        or stage.get("transient_mode") != "restart"
        or not reference
        or not any("max_first_new_error" in c and "max_abs_error" in c for c in checks)
        or any(key in stage for key in RESTART_FIELDS)
    ):
        raise ModelValidationError("Invalid adaptive restart trial plan")
    choices = stage["restart_choices"]
    options = []
    for choice in choices:
        option = {k: choice[k] for k in _OPTIONAL.intersection(choice)}
        if "bdf_restart_refinement" in choice:
            option.update(
                refinement=choice["bdf_restart_refinement"],
                window_s=choice.get("bdf_restart_window_s"),
            )
        options.append(option)
    rebuilt = stage.copy()
    try:
        configure_candidates([rebuilt], checks, options, factor=None, window=None)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        raise ModelValidationError("Invalid saved adaptive restart controls") from exc
    if rebuilt["restart_choices"] != choices or any(
        type(raw[k]) is not type(value)
        for raw, expected in zip(choices, rebuilt["restart_choices"], strict=True)
        for k, value in expected.items()
    ):
        raise ModelValidationError(
            "Saved adaptive restart controls differ from their refinement and window"
        )


def retryable(quality: dict) -> bool:
    """Only new-frame reference mismatches justify retrying the same verified input."""
    if quality.get(restart_fields.FAILURES):
        return False
    reasons = [failure for metric in quality["checks"] for failure in metric["failures"]]
    return bool(reasons) and all(
        f.get("reason") in ("max_first_new_error", "max_abs_error") and f.get("frame", 0) > 1
        for f in reasons
    )


def history_matches(stage: dict, record: dict) -> bool:
    """History restoration is fixed by the stage, never selected by a trial."""
    if restart_history.KEY not in stage:
        return restart_history.KEY not in record and restart_history.FEATURE not in record
    feature = record.get(restart_history.FEATURE)
    return (
        record.get(restart_history.KEY) == stage[restart_history.KEY]
        and isinstance(feature, str)
        and re.fullmatch(restart_history._TAG, feature) is not None
    )


def trial_record(stage, record, quality, digest):
    if not history_matches(stage, record):
        raise ModelValidationError("Restart trial history differs from the requested field or feature")
    result = dict(
        input_sha256=digest,
        passed=quality["passed"],
        logged_steps=record.get("logged_steps"),
        peak_working_set_bytes=record.get("peak_working_set_bytes"),
    )
    if "bdf_restart_refinement" in stage:
        result.update(
            refinement=stage["bdf_restart_refinement"],
            window_s=stage["bdf_restart_window_s"],
        )
    if "bdf_fixed_step_s" in stage:
        for key in ("bdf_fixed_step_s", "fixed_step_verified", "bdf1_startup_steps", "bdf2_steps"):
            result[key] = record[key]
        result.update({k: record[k] for k in (fixed_bdf.ORDER, "bdf1_steps") if k in record})
    result.update({k: stage[k] for k in _OPTIONAL if k in stage})
    if restart_history.KEY in stage:
        result.update({k: record[k] for k in (restart_history.KEY, restart_history.FEATURE)})
    if restart_fields.RESULT in record:
        result[restart_fields.RESULT] = record[restart_fields.RESULT]
    if restart_fields.FAILURES in quality:
        result[restart_fields.FAILURES] = quality[restart_fields.FAILURES]
    diagnostics = record.get("bdf_restart_diagnostics", {})
    if "first_accepted_step_s" in diagnostics:
        result["first_accepted_step_s"] = diagnostics["first_accepted_step_s"]
    if restart_minimization.POLICY in stage:
        result["output_sha256"] = record["sha256"]
        result["series_sha256"] = quality.get("series_sha256")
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


def matches_trials(
    stage: dict,
    checkpoint: dict,
    source: str | None,
    checks: list[dict] | None = None,
) -> bool:
    """Replay candidate choices in order and bind the selected result to its receipt."""
    choices = stage.get("restart_choices")
    trials = checkpoint.get("restart_trials")
    minimize = restart_minimization.POLICY in stage
    if minimize != ("accepted_trial" in checkpoint) or not history_matches(stage, checkpoint):
        return False
    if choices is None:
        return not {"restart_trials", "restart_initial_step_s", restart_variables.KEY}.intersection(
            checkpoint
        )
    fixed = "bdf_fixed_step_s" in stage
    step_key = "bdf_fixed_step_s" if fixed else "initial_step_s"
    if (
        not source
        or not isinstance(choices, list)
        or not isinstance(trials, list)
        or not 1 <= len(trials) <= trial_limit(stage)
        or checkpoint.get(step_key) != stage.get("initial_step_s")
        or checkpoint.get("max_step_s") != stage.get("max_step_s")
    ):
        return False
    selected_index = checkpoint.get("accepted_trial", len(trials))
    if type(selected_index) is not int or not 1 <= selected_index <= len(trials):
        return False
    verify_search = minimize or restart_minimization.INTERPOLATION in stage
    if verify_search:
        try:
            if (
                not restart_minimization.consistent_decision(stage, trials, checks or [], selected_index)
                or (minimize and next_choice(stage, trials, checks) is not None)
            ):
                return False
        except (ValueError, KeyError, TypeError):
            return False
    selected_choice = None
    for i, trial in enumerate(trials):
        choice = next_choice(stage, trials[:i], checks)
        if i + 1 == selected_index:
            selected_choice = choice
        if (
            not isinstance(trial, dict)
            or not isinstance(choice, dict)
            or not history_matches(stage, trial)
            or trial.get(restart_history.FEATURE) != checkpoint.get(restart_history.FEATURE)
            or (restart_fields.RESULT in trial) != (restart_fields.KEY in stage)
            or restart_fields.FAILURES in trial
            or restart_fields.failures(stage, trial)
            or (i + 1 == selected_index and trial.get(restart_fields.RESULT) != checkpoint.get(restart_fields.RESULT))
            or trial.get("input_sha256") != source
            or (not minimize and trial.get("passed") is not (i == len(trials) - 1))
            or trial.get("refinement") != choice.get("bdf_restart_refinement")
            or trial.get("window_s") != choice.get("bdf_restart_window_s")
            or {k: trial[k] for k in _OPTIONAL if k in trial}
            != {k: choice[k] for k in _OPTIONAL if k in choice}
        ):
            return False
        if fixed:
            startup = trial.get("bdf1_startup_steps")
            second = trial.get("bdf2_steps")
            if (
                trial.get("fixed_step_verified") is not True
                or trial.get("bdf_fixed_step_s") != stage["bdf_fixed_step_s"]
                or trial.get("logged_steps") != checkpoint.get("logged_steps")
                or not fixed_bdf.consistent_counts(stage, trial)
                or (
                    i + 1 == selected_index
                    and (
                        startup != checkpoint.get("bdf1_startup_steps")
                        or second != checkpoint.get("bdf2_steps")
                    )
                )
            ):
                return False
    selected = trials[selected_index - 1]
    if verify_search or checkpoint.get("quality_binding_version") == 2:
        try:
            expected = trial_record({**stage, **selected_choice}, checkpoint, checkpoint["quality"], source)
            if selected.get("errors") != expected["errors"] or (verify_search and selected != expected):
                return False
        except (KeyError, TypeError, AttributeError):
            return False
    if "first_accepted_step_s" in selected:
        stats = checkpoint.get("bdf_restart_diagnostics")
        if (
            not isinstance(stats, dict)
            or stats.get("first_accepted_step_s") != selected["first_accepted_step_s"]
        ):
            return False
    return {k: checkpoint[k] for k in RESTART_FIELDS if k in checkpoint} == selected_choice


def step_expression(stage: dict) -> str:
    """Initial fine steps, then optional caps until the next two requested frames."""
    fallback = f"{stage['max_step_s']}[s]"
    for i, key in ((2, "second_interval_factor"), (1, "first_interval_factor")):
        if key in stage or (i == 1 and "second_interval_factor" in stage):
            cap = stage["max_step_s"] / stage.get(key, 1)
            fallback = f"if(t<{stage['times'][i]}[s],{cap}[s],{fallback})"
    return f"if(t<{stage['restart_until_s']}[s],{stage['restart_max_step_s']}[s],{fallback})"
