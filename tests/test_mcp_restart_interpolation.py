"""Offline restart searches using signed first-frame errors and measured pressure traces."""

import math
from pathlib import Path

import pytest
from test_adaptive_restart import FIRST as REFINE
from test_adaptive_restart import H, _segment
from test_adaptive_restart import queue as _queue
from test_mcp_fixed_replay import DT
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, MARKER, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK, DROP
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_variables import _simulate as _adaptive_solver

from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

submit = _submit
control = _control
queue = _queue
NAME = DROP["name"]
POLICY = {"interpolate_first_new_error": NAME, "max_trials": 2}
BISECT = {"bisect_first_new_error": NAME, "max_trials": 2}
MINIMIZE = {"minimize_restart_error": NAME, "max_trials": 0}
LOW = {KEY: 0.5}
HIGH = {KEY: 1.0}
OPTIONS = [LOW, HIGH, POLICY]


@pytest.mark.parametrize(
    "policy",
    [
        {"interpolate_first_new_error": NAME},
        dict(POLICY, interpolate_first_new_error=True),
        dict(POLICY, interpolate_first_new_error="other"),
        dict(POLICY, extra=1),
        {**POLICY, **BISECT},
        *[dict(POLICY, max_trials=n) for n in (0, -1, 5, True, 1.0, "1", None)],
    ],
)
def test_invalid_interpolation_policy_never_launches(submit, control, policy):
    for preview in (True, False):
        result = _restart(
            submit, control, preflight_only=preview, bdf_restart_candidates=[LOW, HIGH, policy]
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "choices",
    [
        [LOW, POLICY],
        [LOW, POLICY, HIGH],
        [LOW, HIGH, MINIMIZE, POLICY],
        [LOW, HIGH, POLICY, BISECT],
        [LOW, HIGH, REFINE, POLICY],
        [LOW, {**HIGH, **REFINE}, POLICY],
        [LOW, LOW, POLICY],
        # The second restart resolves to 256 / 512 s, duplicating LOW.
        [LOW, {"restart_variables_interval_factors": [512, 256]}, POLICY],
        [LOW, HIGH, {KEY: 2.0}, dict(POLICY, max_trials=4)],
        [*({KEY: i} for i in range(1, 7)), dict(POLICY, max_trials=1)],
    ],
)
def test_every_restart_needs_distinct_variables_and_one_terminal_policy(queue, choices):
    result = queue(bdf_restart_candidates=choices, preflight_only=True)
    assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "target",
    [dict(CHECK, max_first_new_error=0), dict(CHECK, max_abs_error=0), dict(DROP, max_abs_error=1)],
)
def test_positive_limits_on_another_metric_do_not_enable_interpolation(queue, target):
    result = queue(
        quality_checks=[target, dict(CHECK, name="other")],
        bdf_restart_candidates=OPTIONS,
        preflight_only=True,
    )
    assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize(("count", "extra"), [(2, 4), (3, 3), (3, 2), (5, 1)])
def test_preflight_counts_seed_and_bounded_fixed_step_trials(submit, control, count, extra):
    policy = dict(POLICY, max_trials=extra)
    factors = [{"restart_variables_interval_factor": i} for i in range(1, count + 1)]
    options = dict(bdf_restart_candidates=[*factors, policy])
    preview = _restart(submit, control, preflight_only=True, **options)
    assert preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 10 + 10 * (count + extra)
    info = preview["next_restart"]
    assert info["restart_interpolation"] == policy and info["max_trials"] == count + extra
    assert info["candidates"] == [{KEY: i / 2} for i in range(1, count + 1)]
    jobs.subprocess.Popen.assert_not_called()
    jid = _restart(submit, control, **options)["job_id"]
    initial, pending = jobs.read(jobs.directory(jid))["plan"]
    assert "restart_interpolation" not in initial
    assert pending["restart_interpolation"] == policy
    assert pending["restart_choices"] == info["candidates"]
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (-1 / 8, 7 / 8, 0.5625),
        (7 / 8, -1 / 8, 0.9375),
        (-1 / 8, 1.0, 0.75),
        (1.0, -1 / 8, 0.75),
    ],
)
def test_only_ratios_outside_closed_guard_interval_use_midpoints(
    submit, control, left, right, expected
):
    jid = _restart(submit, control, bdf_restart_candidates=OPTIONS)["job_id"]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0),
        _attempt(2, LOW, error=left),
        _attempt(2, HIGH, error=right),
        _attempt(2, {KEY: expected}, error=-1 / 16),
    )
    job_worker.main(jid, 1)
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page[KEY] == expected and page["accepted_trial"] == 3
    assert page["rows"][0]["signed_error"] == -1 / 16
    assert job_worker.execute_java.call_count == 4


@pytest.mark.parametrize(
    ("peak", "proposals", "rejection"),
    [(2.0, [1.25, 1.0625], 0.375), (1.0, [0.75, 0.875], 0.125)],
)
def test_adjacent_sign_changes_are_ranked_by_both_normalized_errors(
    submit, control, peak, proposals, rejection
):
    # [1, 2] scores 6. A later peak at 0.5 changes the score of [0.5, 1]
    # from 8 to 4, reversing the ranking despite identical startup errors.
    choices = [{KEY: 2.0}, LOW, HIGH, POLICY]
    jid = _restart(submit, control, bdf_restart_candidates=choices)["job_id"]
    values = [2.0, 0.5, 1.0, *proposals]
    errors = [0.375, 0.125, -0.125, rejection, 0.03125]
    attempts = [_attempt(2, {KEY: dt}, error=e) for dt, e in zip(values, errors, strict=True)]
    attempts[1][1][-1] += peak
    job_worker.execute_java.side_effect = _simulate(_attempt(0), *attempts)
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded", job.get("error")
    seed, last = job["checkpoints"]
    trials = last["restart_trials"]
    assert [t[KEY] for t in trials] == values
    assert [t["passed"] for t in trials] == [False] * 4 + [True]
    assert [t["errors"][0]["first_new_signed_error"] for t in trials] == errors
    for call, trial in zip(job_worker.execute_java.call_args_list[1:], trials, strict=True):
        assert call.kwargs["source_model"] == Path(seed["path"])
        assert trial["input_sha256"] == seed["sha256"]
        assert trial["fixed_step_verified"] and trial["bdf_fixed_step_s"] == DT
        assert trial["logged_steps"] == 10
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page[KEY] == proposals[-1] and page["rows"][0]["signed_error"] == errors[-1]


def test_capped_worker_uses_only_neighbors_and_stops_at_first_pass_per_restart(queue):
    jid = queue(bdf_restart_candidates=[LOW, {KEY: 2.0}, HIGH, POLICY])["job_id"]
    # The smaller errors at 0.5 and 2 are not adjacent. Only [1, 2] is eligible.
    job_worker.execute_java.side_effect = _adaptive_solver(
        (_segment(0), ""),
        (_segment(6, error=0.125), f"{MARKER}0.5\n"),
        (_segment(6, error=-0.125), f"{MARKER}2.0\n"),
        (_segment(6, error=0.375), f"{MARKER}1.0\n"),
        (_segment(6), f"{MARKER}1.75\n"),
        (_segment(12), f"{MARKER}0.5\n"),
    )
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded", job.get("error")
    _, middle, final = job["checkpoints"]
    assert [t[KEY] for t in middle["restart_trials"]] == [0.5, 2.0, 1.0, 1.75]
    assert [t[KEY] for t in final["restart_trials"]] == [0.5]
    assert middle["max_step_s"] == final["max_step_s"] == H
    assert job_worker.execute_java.call_count == 6
    assert jobs.read_checkpoint_series(jid, 3, NAME)["accepted_trial"] == 1


@pytest.mark.parametrize("case", ["same_sign", "exact_zero", "no_float", "seam", "exhausted"])
def test_failed_search_never_extrapolates_or_publishes(submit, control, tmp_path, case):
    right = {KEY: math.nextafter(0.5, math.inf)} if case == "no_float" else HIGH
    second = _attempt(2, right, error=-0.375 if case == "same_sign" else 0.375)
    attempts = [_attempt(2, LOW, error=-0.125), second]
    if case == "exact_zero":
        second[1][1] -= 0.375
        second[1][-1] += 0.5
    if case == "seam":
        second[1][0] += 0.125
    if case == "exhausted":
        attempts.append(_attempt(2, {KEY: 0.625}, error=0.375))
    jid = _restart(
        submit,
        control,
        quality_checks=[dict(CHECK, max_seam_gap=0.0)],
        bdf_restart_candidates=[LOW, right, dict(POLICY, max_trials=1)],
    )["job_id"]
    job_worker.execute_java.side_effect = _simulate(_attempt(0), *attempts)
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "RESULT_QUALITY_FAILED", status
    assert status["completed"] == 1 and status["can_resume"]
    assert len(status["failed_restart_trials"]) == len(attempts)
    assert job_worker.execute_java.call_count == len(attempts) + 1
    assert not (tmp_path / "segmented.mph").exists()
    directory = jobs.directory(jid)
    assert Path(status["latest_checkpoint"]["path"]).is_file()
    assert not list(directory.glob("attempt-1-stage-2-trial-*.mph"))
    assert len(list(directory.glob("attempt-1-stage-2-trial-*.log"))) == len(attempts)


@pytest.mark.parametrize("old", [BISECT, MINIMIZE])
def test_recovery_replaces_a_search_without_replaying_the_seed(submit, control, old):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, old])["job_id"]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0), _attempt(2, LOW, error=0.125), _attempt(2, HIGH, error=0.375)
    )
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    choices = [LOW, {KEY: 1.5}, POLICY]
    options = dict(bdf_restart_candidates=choices)
    preview = jobs.resume_job(jid, preflight_only=True, **options)
    assert preview["expected_steps"] == 10 and preview["max_steps_with_retries"] == 40
    assert preview["next_restart"]["restart_interpolation"] == POLICY
    assert jobs.read(directory) == failed
    assert jobs.resume_job(jid, **options)["attempt"] == 2
    job_worker.execute_java.side_effect = _simulate(
        _attempt(2, LOW, error=-0.125),
        _attempt(2, choices[1], error=0.375),
        _attempt(2, {KEY: 0.75}),
    )
    job_worker.main(jid, 2)
    done = jobs.read(directory)
    assert done["state"] == "succeeded", done.get("error")
    assert done["checkpoints"][0] == failed["checkpoints"][0]
    assert done["checkpoints"][1][KEY] == 0.75
    assert done["plan"][1]["restart_interpolation"] == POLICY
    assert not {"restart_bisection", "restart_minimization"}.intersection(done["plan"][1])


@pytest.mark.parametrize(
    "replacement", [dict(bdf_restart_candidates=[LOW]), dict(bdf_restart_refinement=2)]
)
def test_replacing_interpolation_clears_every_pending_policy(queue, replacement):
    jid = queue(bdf_restart_candidates=OPTIONS)["job_id"]
    directory = jobs.directory(jid)
    with jobs.control(directory):
        jobs.write(directory, jobs.read(directory), state="cancelled", phase="stopped")
    stopped = jobs.read(directory)
    assert (
        jobs.resume_job(jid, preflight_only=True)["next_restart"]["restart_interpolation"] == POLICY
    )
    preview = jobs.resume_job(jid, preflight_only=True, **replacement)
    assert "restart_interpolation" not in preview["next_restart"]
    assert jobs.read(directory) == stopped
    assert jobs.resume_job(jid, **replacement)["attempt"] == 2
    assert all("restart_interpolation" not in s for s in jobs.read(directory)["plan"])
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "damage",
    [
        "interpolant",
        "sign",
        "premature_pass",
        "accepted_trace",
        "budget",
        "bad_peak_time",
        "seam_peak",
        "peak_at_first",
        "later_peak_tie",
        "missing_time",
    ],
)
def test_rebound_receipts_cannot_authorize_an_impossible_search(submit, control, damage):
    jid = _restart(submit, control, bdf_restart_candidates=OPTIONS)["job_id"]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0),
        _attempt(2, LOW, error=-0.125),
        _attempt(2, HIGH, error=0.375),
        _attempt(2, {KEY: 0.625}, error=0.375),
        _attempt(2, {KEY: 0.53125}),
    )
    job_worker.main(jid, 1)
    assert jobs.read_checkpoint_series(jid, 2, NAME)["accepted_trial"] == 4
    directory = jobs.directory(jid)
    job = jobs.read(directory)
    cp = job["checkpoints"][-1]
    trials = cp["restart_trials"]
    if damage == "interpolant":
        trials[2][KEY] = 0.75
    elif damage == "sign":
        trials[0]["errors"][0]["first_new_signed_error"] = 0.125
    elif damage == "premature_pass":
        trials[1]["passed"] = True
    elif damage == "accepted_trace":
        trials[-1]["errors"][0].update(first_new_signed_error=1 / 32, max_abs_error=1 / 32)
    elif damage == "bad_peak_time":
        trials[1]["errors"][0]["max_abs_error_time_s"] = 1.875
    elif damage == "seam_peak":
        trials[1]["errors"][0]["max_abs_error_time_s"] = job["plan"][1]["times"][0]
    elif damage == "peak_at_first":
        trials[1]["errors"][0]["max_abs_error"] = 0.5
    elif damage == "later_peak_tie":
        trials[1]["errors"][0]["max_abs_error_time_s"] = job["plan"][1]["times"][-1]
    elif damage == "missing_time":
        del trials[1]["errors"][0]["max_abs_error_time_s"]
    else:
        job["plan"][1]["restart_interpolation"]["max_trials"] = 1
    cp["acceptance_sha256"] = reference_run.acceptance_digest(job, cp)
    jobs.write(directory, job)
    result = jobs.read_checkpoint_series(jid, 2, NAME, limit=1)
    assert result.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in result
