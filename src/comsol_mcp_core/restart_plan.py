"""Compact, read-only previews of transient checkpoint restarts."""

SEARCH_KEYS = {
    "restart_bisection": "bisect_first_new_error",
    "restart_minimization": "minimize_restart_error",
    "restart_interpolation": "interpolate_first_new_error",
}

_BDF_FIELDS = (
    "restart_probe_fields",
    "restart_field_limits",
    "restart_history_field",
    "solver_backend",
    "solver_cores",
    "gpu_options",
    "bdf_fixed_step_s",
    "bdf_fixed_order",
    "bdf_steps_per_interval",
    "bdf_initial_step_s",
    "bdf_relative_tolerance",
    "bdf_segregated_tolerance_factor",
    "bdf_segregated_jacobian_update",
    "max_step_s",
    "initial_step_s",
    "bdf_restart_refinement",
    "bdf_restart_window_s",
    "restart_max_step_s",
    "restart_until_s",
)


def trial_limit(stage: dict) -> int:
    """Number of solver launches budgeted for this stage, including the first."""
    policy = next((stage[k] for k in SEARCH_KEYS if k in stage), {})
    return len(stage.get("restart_choices", [])) + policy.get("max_trials", 0) or 1


def fixed_sampling(stage: dict, startup: int | None = None) -> dict:
    """Map an aligned fixed grid to local step numbers without inferring unsaved values."""
    if "bdf_fixed_step_s" not in stage or not stage.get("seed") or stage.get("transient_mode") != "restart":
        return {}
    points = stage["times"]
    start = points[0]
    dt = stage["bdf_fixed_step_s"]
    first = round((points[1] - start) / dt)
    prefix = saved_startup = 0
    for index in range(1, len(points)):
        step = round((points[index] - start) / dt)
        if step == index:
            prefix = index
        if startup is not None and step <= startup:
            saved_startup += 1
        if step != index and (startup is None or step > startup):
            break
    result = dict(
        first_new_solver_step=first, unsaved_before_first_new=first - 1,
        consecutive_steps_saved=prefix,
    )
    if startup is not None:
        result.update(unsaved_bdf1_steps=startup - saved_startup)
        if stage.get("bdf_fixed_order") == 1:
            result["unsaved_order1_steps"] = round((points[-1] - start) / dt) - (len(points) - 1)
    if first > 1:
        result["warning"] = (
            "The first new output skips internal solver steps. "
            "Pressure peaks before that output are not assessed."
        )
    return {"fixed_step_sampling": result}


def restart_preview(plan: list[dict], completed: int, continuation: dict | None = None) -> dict:
    """Describe the next seeded time segment in a validated solve plan."""
    pending = (
        (index, stage)
        for index, stage in enumerate(plan, start=1)
        if index > completed
        and stage.get("seed")
        and "times" in stage
        and stage.get("transient_mode", "restart") == "restart"
    )
    first = next(pending, None)
    if first is None:
        return {}

    index, stage = first
    info = {
        "stage_index": index,
        "start_time_s": stage["times"][0],
        "first_new_time_s": stage["times"][1],
        "remaining_restarts": 1 + sum(1 for _ in pending),
        "check_first_frame": True,
        **fixed_sampling(stage),
        **{key: stage[key] for key in _BDF_FIELDS if key in stage},
    }
    if "startup_original_times" in stage:
        times = stage["startup_original_times"]
        info.update(original_first_new_time_s=times[1], interval_factor_basis_s=times[1] - times[0])
    if "bdf_restart_refinement" in stage:
        info["effective_window_s"] = stage.get("bdf_restart_window_s", stage["max_step_s"])
    if "restart_choices" in stage:
        info["candidates"] = stage["restart_choices"]
        info["max_trials"] = trial_limit(stage)
        if continuation and continuation["stage_index"] == index:
            count = continuation["completed_trials"]
            info.update(
                completed_trials=count, next_trial=count + 1,
                remaining_trials=info["max_trials"] - count, next_candidate=continuation["next_candidate"],
            )
        for key in SEARCH_KEYS:
            if key in stage:
                info[key] = stage[key]
    return {"next_restart": info}
