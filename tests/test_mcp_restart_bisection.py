"""Offline reference-checked bisection of the Variables initialization timestep."""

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

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

submit = _submit
control = _control
queue = _queue
BISECT = "bisect_first_new_error"
POLICY = {BISECT: DROP["name"], "max_trials": 2}
LOW = {KEY: 0.5}
HIGH = {KEY: 1.0}
MID = {KEY: 0.75}
OPTIONS = [LOW, HIGH, POLICY]


@pytest.mark.parametrize(
    "policy",
    [
        {BISECT: DROP["name"]},
        {"max_trials": 2},
        {**POLICY, BISECT: True},
        {**POLICY, BISECT: "different_metric"},
        {**POLICY, "extra": None},
        {**POLICY, KEY: 0.25},
        *[dict(POLICY, max_trials=value) for value in (0, -1, True, "1", 1.0, 5, None)],
    ],
)
def test_invalid_bisection_requests_do_not_launch(submit, control, policy):
    for preview in (True, False):
        response = _restart(
            submit, control, bdf_restart_candidates=[LOW, HIGH, policy], preflight_only=preview
        )
        assert response.get("error_code") == "INVALID_PARAMETER", response
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "candidates",
    [
        [POLICY],
        [LOW, POLICY],
        [LOW, POLICY, HIGH],
        [LOW, HIGH, POLICY, POLICY],
        [LOW, HIGH, REFINE, POLICY],
        [{**LOW, **REFINE}, HIGH, POLICY],
        [{KEY: i} for i in range(1, 6)] + [POLICY],
    ],
)
def test_capped_search_requires_terminal_budget_and_only_variables_trials(queue, candidates):
    response = queue(bdf_restart_candidates=candidates, preflight_only=True)
    assert response.get("error_code") == "INVALID_PARAMETER", response
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_search_requires_first_new_limit_on_the_named_metric(submit, control):
    # A first-new limit on another metric must not enable search on the target.
    checks = [dict(DROP, max_abs_error=0.25), dict(CHECK, name="other")]
    result = _restart(submit, control, quality_checks=checks, bdf_restart_candidates=OPTIONS)
    assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()


def test_search_uses_tightest_sorted_bracket_and_rebuilds_it_after_each_rejection(submit, control):
    # The checkpoint-to-next-output gap is 0.5 s. The factor resolves to 1 s.
    candidates = [{KEY: 2.0}, LOW, {"restart_variables_interval_factor": 2}, POLICY]
    preview = _restart(submit, control, preflight_only=True, bdf_restart_candidates=candidates)
    assert preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 60
    info = preview["next_restart"]
    assert info["candidates"] == [{KEY: 2.0}, LOW, HIGH]
    assert info["restart_bisection"] == POLICY and info["max_trials"] == 5
    jobs.subprocess.Popen.assert_not_called()

    jid = _restart(submit, control, bdf_restart_candidates=candidates)["job_id"]
    # Positive at 0.5 and 2, negative at 1. The narrower bracket is [0.5, 1].
    # The negative midpoint reduces this to [0.5, 0.75].
    values = [2.0, 0.5, 1.0, 0.75, 0.625]
    errors = [0.25, 0.125, -0.25, -0.125, 0.0625]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0),
        *(_attempt(2, {KEY: dt}, error=err) for dt, err in zip(values, errors, strict=True)),
    )
    job_worker.main(jid, 1)
    completed = jobs.read(jobs.directory(jid))
    assert completed["state"] == "succeeded", completed.get("error")
    assert "restart_bisection" not in completed["plan"][0]
    assert completed["plan"][1]["restart_bisection"] == POLICY
    assert completed["plan"][1]["restart_choices"] == info["candidates"]
    seed, last = completed["checkpoints"]
    trials = last["restart_trials"]
    assert [trial[KEY] for trial in trials] == values
    assert [trial["passed"] for trial in trials] == [False] * 4 + [True]
    assert [trial["errors"][0]["first_new_signed_error"] for trial in trials] == errors
    for call, trial in zip(job_worker.execute_java.call_args_list[1:], trials, strict=True):
        assert call.kwargs["source_model"] == Path(seed["path"])
        assert trial["input_sha256"] == seed["sha256"]
        assert trial["bdf_fixed_step_s"] == DT and trial["fixed_step_verified"]
        assert trial["logged_steps"] == 10
    page = jobs.read_checkpoint_series(jid, 2, DROP["name"], offset=1, limit=1)
    assert page[KEY] == 0.625 and page["accepted_trial"] == 5
    assert page["rows"][0]["signed_error"] == errors[-1]
    jobs.verify_accepted_results(completed)

    # Rebind the summary to isolate independent validation of the midpoint choice.
    trials[3][KEY] = 0.875
    last["acceptance_sha256"] = reference_run.acceptance_digest(completed, last)
    with pytest.raises(ModelValidationError):
        jobs.verify_accepted_results(completed)


def test_capped_search_starts_afresh_at_each_restart_and_stops_on_acceptance(queue):
    jid = queue(bdf_restart_candidates=OPTIONS)["job_id"]
    job_worker.execute_java.side_effect = _adaptive_solver(
        (_segment(0), ""),
        (_segment(6, error=-0.125), f"{MARKER}0.5\n"),
        (_segment(6, error=0.25), f"{MARKER}1.0\n"),
        (_segment(6), f"{MARKER}0.75\n"),
        (_segment(12), f"{MARKER}0.5\n"),
    )
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded", job.get("error")
    _, middle, final = job["checkpoints"]
    assert [t[KEY] for t in middle["restart_trials"]] == [0.5, 1.0, 0.75]
    assert [t[KEY] for t in final["restart_trials"]] == [0.5]
    assert middle["max_step_s"] == final["max_step_s"] == H
    assert job_worker.execute_java.call_count == 5
    jobs.verify_accepted_results(job)


@pytest.mark.parametrize("case", ["same_sign", "no_float", "zero", "seam", "exhausted"])
def test_no_more_trials_when_the_search_cannot_continue(submit, control, tmp_path, case):
    right = {KEY: math.nextafter(0.5, math.inf)} if case == "no_float" else HIGH
    first = _attempt(2, LOW, error=-0.125)
    second = _attempt(2, right, error=-0.25 if case == "same_sign" else 0.25)
    attempts = [first, second]
    if case == "zero":
        second[1][1] -= 0.25
        second[1][2] += 0.5  # Exact first-new match, but a later frame fails.
    if case == "seam":
        second[1][0] += 0.125  # Not retryable even though first-new errors bracket zero.
    if case == "exhausted":
        attempts.extend([_attempt(2, MID, error=-0.125), _attempt(2, {KEY: 0.875}, error=0.125)])
    jid = _restart(
        submit,
        control,
        quality_checks=[dict(CHECK, max_seam_gap=0.0)],
        bdf_restart_candidates=[LOW, right, POLICY],
    )["job_id"]
    job_worker.execute_java.side_effect = _simulate(_attempt(0), *attempts)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["job_error_code"] == "RESULT_QUALITY_FAILED", state
    assert state["completed"] == 1 and state["can_resume"]
    assert len(state["failed_restart_trials"]) == len(attempts)
    assert job_worker.execute_java.call_count == len(attempts) + 1
    assert not (tmp_path / "segmented.mph").exists()


def test_replacing_pending_choices_clears_bisection_and_keeps_existing_checkpoint(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=OPTIONS)["job_id"]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0), _attempt(2, LOW, error=0.125), _attempt(2, HIGH, error=0.25)
    )
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    retained = jobs.resume_job(jid, preflight_only=True)
    assert retained["next_restart"]["restart_bisection"] == POLICY
    assert retained["max_steps_with_retries"] == 40
    options = dict(bdf_restart_candidates=[MID])
    preview = jobs.resume_job(jid, preflight_only=True, **options)
    assert "restart_bisection" not in preview["next_restart"]
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == 10
    assert jobs.read(directory) == failed
    assert jobs.resume_job(jid, **options)["attempt"] == 2
    job_worker.execute_java.side_effect = _simulate(_attempt(2, MID))
    job_worker.main(jid, 2)
    final = jobs.read(directory)
    assert final["state"] == "succeeded", final.get("error")
    assert final["checkpoints"][0] == failed["checkpoints"][0]
    assert "restart_bisection" not in final["plan"][1]
    assert final["checkpoints"][1][KEY] == 0.75
