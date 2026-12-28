"""Explicit transient checkpoints on the requested grid, without a JVM."""

import math
from pathlib import Path

import pytest
from test_fixed_bdf import fixed
from test_mcp_fixed_replay import _prefix_solver
from test_mcp_fixed_replay import control as _control
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
continuous = _continuous
CUTS = [TIMES[1], TIMES[3]]


def _options(**changes):
    # The shared submit fixture otherwise sets checkpoint_every=2.
    return {"checkpoint_every": None, "checkpoint_times_s": CUTS, **changes}


@pytest.mark.parametrize(
    "changes",
    [
        {"checkpoint_times_s": bad}
        for bad in (
            [],
            0.5,
            "0.5",
            (0.5,),
            [None],
            ["0.5"],
            [math.nan],
            [math.inf],
            [-math.inf],
            [-0.5],
            [3.0],
            [TIMES[0]],
            [*CUTS, TIMES[-1]],
            [TIMES[1], TIMES[1]],
            CUTS[::-1],
            [math.nextafter(TIMES[1], math.inf)],
            [0.5, 1.0],  # Aligned to the BDF step but not a requested output.
        )
    ]
    + [
        {"time_points_s": [0, 1, 2], "checkpoint_times_s": [True]},
        {"time_points_s": [-1, 0, 1], "checkpoint_times_s": [False]},
        {"checkpoint_every": 1},
        {"checkpoint_every": 20},
        {"time_points_s": None},
        {"time_points_s": None, "stationary_batches": [2, 3]},
        {"time_points_s": None, "solver_tag": None, "study_tags": ["init"]},
    ],
)
def test_incompatible_checkpoint_requests_stop_before_launch(submit, changes):
    for preview in (True, False):
        result = submit(
            **_options(**changes),
            bdf_steps_per_interval=None,
            quality_checks=[DROP],
            preflight_only=preview,
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    ("options", "ends"), [({}, [20, 40, 41]), ({"checkpoint_every": 15}, [15, 30, 41])]
)
def test_omitting_times_keeps_periodic_splitting(submit, tmp_path, options, ends):
    # Use the fixture's isolated store and process mocks, but truly omit checkpoint_every.
    ticket = jobs.submit_solve(
        str(tmp_path / "duct.mph"),
        str(tmp_path / "out.mph"),
        solver_tag="sol1",
        time_points_s=list(range(42)),
        **options,
    )
    plan = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    assert [s["times"][-1] for s in plan] == ends
    assert [s["times"][0] for s in plan] == [0, *ends[:-1]]
    job_worker.execute_java.assert_not_called()


def test_explicit_integer_times_are_absolute_and_exclude_the_final_endpoint(submit):
    grid = [-1.5, -1.0, -0.25, 0.0, 0.75, 2.0]
    args = _options(time_points_s=grid, checkpoint_times_s=[-1, 0], study_tags=["init"])
    info = fixed(submit, **args, preflight_only=True)
    assert info["total"] == 4 and info["checkpoint_times_s"] == [-1.0, 0.0]
    assert info["expected_steps"] == 28
    assert info["next_restart"]["stage_index"] == 3
    jid = fixed(submit, **args)["job_id"]
    study, *stages = jobs.read(jobs.directory(jid))["plan"]
    assert study["study"] == "init" and "times" not in study
    assert [s["times"] for s in stages] == [grid[:2], grid[1:4], grid[3:]]


def test_trial_budget_uses_each_restart_span_and_local_output_gap(submit, control):
    args = _options(
        checkpoint_times_s=TIMES[1:3],
        quality_checks=[CHECK],
        reference_job_id=control,
        bdf_restart_candidates=[
            {"restart_variables_interval_factor": 1},
            {"restart_variables_interval_factor": 2},
            {"minimize_restart_error": CHECK["name"], "max_trials": 1},
        ],
    )
    preview = fixed(submit, **args, preflight_only=True)
    assert preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 4 + 3 * (6 + 10)
    assert preview["next_restart"]["start_time_s"] == TIMES[1]
    assert preview["next_restart"]["first_new_time_s"] == TIMES[2]
    assert preview["next_restart"]["remaining_restarts"] == 2
    jid = fixed(submit, **args)["job_id"]
    first, middle, last = jobs.read(jobs.directory(jid))["plan"]
    assert "restart_choices" not in first
    key = "restart_variables_timestep_s"
    assert middle["restart_choices"] == [{key: 0.75}, {key: 1.5}]
    assert last["restart_choices"] == [{key: 0.5}, {key: 1.0}]
    job_worker.execute_java.assert_not_called()


def _segments(mode):
    for begin, end in [(0, 2), (1, 4), (3, 5)]:
        start = 0 if mode == "replay" else begin
        yield TIMES[start:end], PRESSURE[start:end]


@pytest.mark.parametrize(("mode", "steps"), [("restart", [4, 10, 6]), ("replay", [4, 14, 20])])
def test_cancelled_fixed_job_retains_exact_cuts_and_remaining_cost(
    submit, control, tmp_path, mode, steps
):
    args = _options(transient_mode=mode, quality_checks=[CHECK], reference_job_id=control)
    preview = fixed(submit, **args, preflight_only=True)
    assert preview["total"] == 3 and preview["checkpoint_times_s"] == CUTS
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == sum(steps)
    assert ("next_restart" in preview) == (mode == "restart")
    jid = fixed(submit, **args)["job_id"]
    directory = jobs.directory(jid)
    segments = list(_segments(mode))
    first = _prefix_solver(segments[0])

    def stop_on_second_segment(code, **kwargs):
        if job_worker.execute_java.call_count == 2:
            assert jobs.cancel_job(jid)["state"] == "cancelling"
            raise job_worker.Cancelled
        return first(code, **kwargs)

    job_worker.execute_java.side_effect = stop_on_second_segment
    job_worker.main(jid, 1)
    stopped = jobs.get_job_status(jid)
    assert stopped["state"] == "cancelled" and stopped["completed"] == 1
    assert stopped["checkpoint_times_s"] == CUTS and not (tmp_path / "segmented.mph").exists()
    saved = jobs.read(directory)
    retry = jobs.resume_job(jid, preflight_only=True)
    assert retry["checkpoint_times_s"] == CUTS
    assert retry["expected_steps"] == retry["max_steps_with_retries"] == sum(steps[1:])
    assert retry["recovery"]["next_stage"] == 2 and jobs.read(directory) == saved
    if mode == "restart":
        assert retry["next_restart"]["start_time_s"] == CUTS[0]
        assert retry["next_restart"]["first_new_time_s"] == TIMES[2]
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.execute_java.side_effect = _prefix_solver(*segments[1:])
    job_worker.main(jid, 2)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded" and status["checkpoint_times_s"] == CUTS
    records = jobs.list_checkpoints(jid)["checkpoints"]
    assert records[0] == stopped["latest_checkpoint"]
    assert [c["logged_steps"] for c in records] == steps
    assert [c["time_s"] for c in records] == [*CUTS, TIMES[-1]]
    for index, (grid, values) in enumerate(segments, 1):
        record = records[index - 1]
        assert record["fixed_step_verified"]
        if index > 1:
            source = (
                Path(records[index - 2]["path"]) if mode == "restart" else tmp_path / "duct.mph"
            )
            assert job_worker.execute_java.call_args_list[index].kwargs["source_model"] == source
        page = jobs.read_checkpoint_series(jid, index, DROP["name"])
        assert [row["time_s"] for row in page["rows"]] == grid
        assert [row["reference_value"] for row in page["rows"]] == values
        assert [row["global_frame"] for row in page["rows"]] == [TIMES.index(t) + 1 for t in grid]
        new = [None, 2, 2] if mode == "restart" else [None, 3, 5]
        assert page["first_new_frame"] == new[index - 1]


@pytest.mark.parametrize("mode", ["restart", "replay"])
def test_adaptive_cap_and_reference_apply_to_all_unequal_segments(submit, continuous, mode):
    args = _options(reference_job_id=continuous, transient_mode=mode)
    jid = submit(**args)["job_id"]
    plan = jobs.read(jobs.directory(jid))["plan"]
    assert [s["times"] for s in plan] == [TIMES[:2], TIMES[1:4], TIMES[3:]]
    assert [s["max_step_s"] for s in plan] == [0.125] * 3
    assert [s["initial_step_s"] for s in plan] == [0.0025] * 3
    job_worker.execute_java.side_effect = _solver(*_segments(mode))
    job_worker.main(jid, 1)
    done = jobs.get_job_status(jid)
    assert done["state"] == "succeeded" and done["completed"] == 3
    records = jobs.list_checkpoints(jid)["checkpoints"]
    refs = [c["quality"]["checks"][0]["reference"] for c in records]
    assert [r["first_new_time_s"] for r in refs] == [None, TIMES[2], TIMES[4]]
    assert all(r["max_abs_error"] == 0 for r in refs)


@pytest.mark.parametrize(
    "damage",
    [
        "schedule",
        "missing_schedule",
        "boundary",
        "both",
        "seed",
        "middle_time",
        "bool",
        "mode",
        "removed_stage_pins",
        "job_digest",
    ],
)
def test_changed_checkpoint_plan_is_rejected_before_resume(submit, damage):
    grid = [0.0, 1.0, 1.25, 1.75, 2.5]
    args = _options(time_points_s=grid, checkpoint_times_s=[1.0, 1.75])
    jid = fixed(submit, **args)["job_id"]
    assert jobs.cancel_job(jid)["state"] == "cancelling"
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    with jobs.control(directory):
        saved = jobs.read(directory)
        assert saved["state"] == "cancelled"
        if damage in ("schedule", "both"):
            saved["checkpoint_times_s"] = grid[1:3]
        if damage == "removed_stage_pins":
            del saved["checkpoint_times_s"]
            for stage in saved["plan"]:
                del stage["checkpoint_schedule_sha256"]
        elif damage == "job_digest":
            saved["checkpoint_schedule_sha256"] = "0" * 64
        if damage in ("boundary", "both", "removed_stage_pins"):
            # Both segments remain internally valid, fixed-step aligned and continuous.
            saved["plan"][1]["times"] = grid[1:3]
            saved["plan"][2]["times"] = grid[2:]
        elif damage == "missing_schedule":
            del saved["checkpoint_times_s"]
        elif damage == "middle_time":
            saved["plan"][1]["times"][1] = 1.5
        elif damage == "bool":
            # True == 1.0 in Python, but this duplicate of the seam is not a valid time.
            saved["plan"][1]["times"][0] = True
        elif damage == "mode":
            for stage in saved["plan"]:
                stage.update(transient_mode="replay", seed=False)
        elif damage == "seed":
            saved["plan"][2]["seed"] = False
        jobs.write(directory, saved)
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    assert jobs.read(directory) == saved
    assert jobs.subprocess.Popen.call_count == 1
    job_worker.execute_java.assert_not_called()
