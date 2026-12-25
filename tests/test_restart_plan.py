"""Offline previews of actual checkpoint resumes, without launching a worker."""

from copy import deepcopy

import pytest

from hydro_disturb_bench.mcp.restart_plan import restart_preview


@pytest.mark.parametrize(
    "plan, completed",
    [
        ([], 0),
        ([{"study": "steady"}, {"solver": "sol1"}], 0),
        ([{"seed": True, "iterations": 4}], 0),
        ([{"seed": False, "times": [0, 1]}], 0),
        ([{"seed": True, "transient_mode": "replay", "times": [0, 1]}], 0),
        ([{"seed": True, "times": [0, 1]}], 1),
    ],
)
def test_no_pending_transient_restart(plan, completed):
    assert restart_preview(plan, completed) == {}


def test_unbounded_preview_keeps_plan_indices_and_omits_timeline():
    plan = [
        {"study": "initial"},
        {"seed": False, "times": [0.0, 0.1]},
        {"seed": True, "times": [0.1, 0.13, 0.21], "seed_tag": "private"},
        {"seed": True, "times": [0.21, 0.28], "max_step_s": 0.01},
    ]
    expected = {
        "stage_index": 3,
        "start_time_s": 0.1,
        "first_new_time_s": 0.13,
        "remaining_restarts": 2,
        "check_first_frame": True,
    }
    assert restart_preview(plan, 0) == restart_preview(plan, 2) == {"next_restart": expected}
    assert restart_preview(plan, 3) == {
        "next_restart": {
            **expected,
            "stage_index": 4,
            "start_time_s": 0.21,
            "first_new_time_s": 0.28,
            "remaining_restarts": 1,
            "max_step_s": 0.01,
        }
    }
    assert restart_preview(plan, 4) == {}


@pytest.mark.parametrize("window", [None, 0.2])
def test_refined_preview_uses_requested_duration_without_subtracting_rounded_times(window):
    limits = {
        "bdf_steps_per_interval": 2,
        "initial_step_s": 0.001,
        "max_step_s": 0.05,
        "bdf_restart_refinement": 4,
        "restart_max_step_s": 0.0125,
        "restart_until_s": 0.3 if window else 0.1 + 0.05,
    }
    if window is not None:
        limits["bdf_restart_window_s"] = window
    plan = [
        {"seed": False, "times": [0.0, 0.1]},
        {"seed": True, "transient_mode": "restart", "times": [0.1, 0.3], **limits},
    ]
    original = deepcopy(plan)
    assert restart_preview(plan, 1) == {
        "next_restart": {
            "stage_index": 2,
            "start_time_s": 0.1,
            "first_new_time_s": 0.3,
            "remaining_restarts": 1,
            "check_first_frame": True,
            **limits,
            "effective_window_s": 0.05 if window is None else window,
        }
    }
    assert plan == original
