"""Offline validation of opt-in joint error minimization at BDF restarts."""

import pytest
from test_adaptive_restart import FIRST as REFINE
from test_adaptive_restart import queue as _queue
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _restart
from test_mcp_reference_jobs import CHECK, DROP
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
queue = _queue
LOW = {KEY: 0.5}
HIGH = {KEY: 1.0}
MINIMIZE = {"minimize_restart_error": DROP["name"], "max_trials": 0}
BISECT = {"bisect_first_new_error": DROP["name"], "max_trials": 2}


@pytest.mark.parametrize(
    "policy",
    [
        {"minimize_restart_error": DROP["name"]},
        dict(MINIMIZE, minimize_restart_error=True),
        dict(MINIMIZE, minimize_restart_error="missing"),
        dict(MINIMIZE, bisect_first_new_error=DROP["name"]),
        dict(MINIMIZE, extra=None),
        *[dict(MINIMIZE, max_trials=x) for x in (False, -1, 5, 1.0, "0", None)],
    ],
)
def test_bad_minimization_policy_cannot_launch(submit, control, policy):
    for preview in (True, False):
        result = _restart(
            submit, control, bdf_restart_candidates=[LOW, HIGH, policy], preflight_only=preview
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "candidates",
    [
        [LOW, MINIMIZE],
        [LOW, MINIMIZE, HIGH],
        [LOW, HIGH, BISECT, MINIMIZE],
        [LOW, HIGH, MINIMIZE, BISECT],
        [LOW, HIGH, MINIMIZE, MINIMIZE],
        [LOW, HIGH, REFINE, MINIMIZE],
        [LOW, {**HIGH, **REFINE}, MINIMIZE],
        [LOW, HIGH, {KEY: 2.0}, dict(MINIMIZE, max_trials=4)],
        [{KEY: i} for i in range(1, 8)] + [MINIMIZE],
        # The capped fixture's output spacing is 1/512 second.
        [LOW, {"restart_variables_interval_factor": 256}, MINIMIZE],
    ],
)
def test_capped_minimization_requires_distinct_variables_and_one_final_policy(queue, candidates):
    result = queue(bdf_restart_candidates=candidates, preflight_only=True)
    assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "target",
    [dict(CHECK, max_first_new_error=0), dict(CHECK, max_abs_error=0), dict(DROP, max_abs_error=1)],
)
def test_both_positive_error_limits_must_belong_to_the_target_metric(queue, target):
    result = queue(
        quality_checks=[target, dict(CHECK, name="other")],
        bdf_restart_candidates=[LOW, HIGH, MINIMIZE],
        preflight_only=True,
    )
    assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize(("count", "extra"), [(2, 0), (2, 4), (3, 2), (6, 0)])
def test_fixed_budget_counts_solver_trials_but_excludes_the_policy_object(submit, control, count, extra):
    policy = dict(MINIMIZE, max_trials=extra)
    options = [{"restart_variables_interval_factor": i} for i in range(1, count + 1)]
    choices = [{KEY: i / 2} for i in range(1, count + 1)]
    args = dict(bdf_restart_candidates=[*options, policy])
    preview = _restart(submit, control, **args, preflight_only=True)
    assert preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 10 + 10 * (count + extra)
    info = preview["next_restart"]
    assert info["candidates"] == choices and info["max_trials"] == count + extra
    assert info["restart_minimization"] == policy and "restart_bisection" not in info
    jobs.subprocess.Popen.assert_not_called()
    jid = _restart(submit, control, **args)["job_id"]
    initial, pending = jobs.read(jobs.directory(jid))["plan"]
    assert "restart_minimization" not in initial and "restart_choices" not in initial
    assert pending["restart_minimization"] == policy and pending["restart_choices"] == choices
    job_worker.execute_java.assert_not_called()


def _stopped(queue, policy):
    """Model a cancellation before the first solver launch in the fixture's temporary store."""
    jid = queue(bdf_restart_candidates=[LOW, HIGH, policy])["job_id"]
    directory = jobs.directory(jid)
    with jobs.control(directory):
        jobs.write(directory, jobs.read(directory), state="cancelled", phase="stopped")
    return jid, directory


@pytest.mark.parametrize(
    ("old", "replacement", "key"),
    [
        (BISECT, {"bdf_restart_candidates": [LOW, HIGH, MINIMIZE]}, "restart_minimization"),
        (MINIMIZE, {"bdf_restart_candidates": [LOW, HIGH, BISECT]}, "restart_bisection"),
        (MINIMIZE, {"bdf_restart_candidates": [LOW]}, None),
        (MINIMIZE, {"bdf_restart_refinement": 2}, None),
    ],
)
def test_resume_replaces_only_one_search_policy_on_all_pending_restarts(queue, old, replacement, key):
    jid, directory = _stopped(queue, old)
    stopped = jobs.read(directory)
    old_key = "restart_minimization" if old == MINIMIZE else "restart_bisection"
    assert jobs.resume_job(jid, preflight_only=True)["next_restart"][old_key] == old
    preview = jobs.resume_job(jid, preflight_only=True, **replacement)
    assert jobs.read(directory) == stopped
    assert jobs.resume_job(jid, **replacement)["attempt"] == 2
    pending = jobs.read(directory)["plan"][1:]
    assert len(pending) == 2
    for item in [preview["next_restart"], *pending]:
        assert old_key not in item
        if key:
            assert item[key] == replacement["bdf_restart_candidates"][-1]
        else:
            assert "restart_bisection" not in item and "restart_minimization" not in item
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "damage",
    [
        {"restart_minimization": dict(MINIMIZE, max_trials=False)},
        {"restart_minimization": dict(MINIMIZE, minimize_restart_error="other")},
        {"restart_bisection": BISECT},
        {"restart_choices": [LOW]},
        {"restart_choices": [LOW, LOW]},
        {"restart_choices": [LOW, {**REFINE, **HIGH}]},
    ],
)
def test_invalid_saved_minimization_blocks_even_a_replacement_policy(queue, damage):
    jid, directory = _stopped(queue, MINIMIZE)
    with jobs.control(directory):
        stopped = jobs.read(directory)
        stopped["plan"][-1].update(damage)
        jobs.write(directory, stopped)
    for preview in (True, False):
        result = jobs.resume_job(jid, bdf_restart_candidates=[LOW], preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    assert jobs.read(directory) == stopped
    assert jobs.subprocess.Popen.call_count == 1
    job_worker.execute_java.assert_not_called()
