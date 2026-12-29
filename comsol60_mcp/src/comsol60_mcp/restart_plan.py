"""Compact, read-only previews of transient checkpoint restarts."""

from __future__ import annotations

_BDF_FIELDS = (
    "bdf_steps_per_interval",
    "max_step_s",
    "initial_step_s",
    "bdf_restart_refinement",
    "bdf_restart_window_s",
    "restart_max_step_s",
    "restart_until_s",
)


def restart_preview(plan: list[dict], completed: int) -> dict:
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
        **{key: stage[key] for key in _BDF_FIELDS if key in stage},
    }
    if "bdf_restart_refinement" in stage:
        info["effective_window_s"] = stage.get("bdf_restart_window_s", stage["max_step_s"])
    if "restart_choices" in stage:
        info["candidates"] = stage["restart_choices"]
        info["max_trials"] = len(stage["restart_choices"])
    return {"next_restart": info}
