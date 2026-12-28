"""Bounded interval refinement and trial evidence under joint error minimization."""

import math

import pytest
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import (
    job_worker,
    jobs,
    reference_run,
    restart_minimization,
)

submit = _submit
control = _control
POLICY = {"minimize_restart_error": CHECK["name"], "max_trials": 2}
STAGE = {"restart_minimization": POLICY}


def _trial(dt, first, peak, passed=True):
    return {
        KEY: dt,
        "passed": passed,
        "errors": [{"name": CHECK["name"], "first_new_signed_error": first, "max_abs_error": peak}],
    }


def test_same_sign_different_limiting_frames_can_improve_after_a_pass(submit, control):
    options = [{KEY: 1.0}, {KEY: 0.5}, POLICY]
    jid = _restart(submit, control, bdf_restart_candidates=options)["job_id"]
    attempts = [_attempt(0)]
    # At 0.5 only startup fails. At 1.0 the full segment is the limiting error.
    # The first midpoint passes with startup limiting. Refine its right side.
    for dt, first, end in [
        (1.0, 1 / 64, 1 / 4),
        (0.5, 1 / 8, 1 / 8),
        (0.75, 1 / 32, 1 / 16),
        (0.875, 1 / 64, 3 / 16),
    ]:
        trial = _attempt(2, {KEY: dt}, error=first)
        trial[1][-1] += end
        attempts.append(trial)
    job_worker.execute_java.side_effect = _simulate(*attempts)
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded", job.get("error")
    cp = job["checkpoints"][-1]
    trials = cp["restart_trials"]
    assert [t[KEY] for t in trials] == [1.0, 0.5, 0.75, 0.875]
    assert [t["passed"] for t in trials] == [True, False, True, True]
    assert cp["accepted_trial"] == 3 and cp[KEY] == 0.75
    assert jobs.read_checkpoint_series(jid, 2, CHECK["name"])["accepted_trial"] == 3
    jobs.verify_accepted_results(job)
    # A valid digest alone must not authorize truncating an already planned search.
    trials.pop()
    cp["acceptance_sha256"] = reference_run.acceptance_digest(job, cp)
    with pytest.raises(ModelValidationError):
        jobs.verify_accepted_results(job)


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        ([(1.0, -0.1, 0.1), (3.0, 0.2, 0.2), (4.0, 0.1, 0.1)], 2.0),
        ([(1.0, 0.1, 0.1), (3.0, 0.2, 0.2), (4.0, 0.1, 0.1)], 3.5),
        ([(1.0, 0.0, 0.1), (2.0, 0.0, 0.1), (3.0, 0.0, 0.1)], 1.5),
        ([(1.0, 0.0, 0.1), (math.nextafter(1.0, math.inf), 0.5, 0.5)], None),
        ([(1.0, 0.0, 0.25), (2.0, 0.125, 0.125), (3.0, 0.0, 0.125)], 2.5),
    ],
)
def test_next_interval_priorities(samples, expected):
    result = restart_minimization.midpoint(STAGE, [_trial(*s) for s in reversed(samples)], [CHECK])
    assert result == (None if expected is None else {KEY: expected})


def test_overflowing_ratios_still_select_a_finite_interior_midpoint():
    stages = [_trial(x, y, y, False) for x, y in [(1.0, 2.0), (2.0, 1.0), (3.0, 0.5)]]
    checks = [dict(CHECK, max_first_new_error=math.ulp(0.0))]
    assert restart_minimization.midpoint(STAGE, stages, checks) == {KEY: 2.5}


@pytest.mark.parametrize("bad", [True, "0", None, math.nan, math.inf, 0.5])
def test_impossible_error_summary_rejected(bad):
    with pytest.raises(ValueError):
        restart_minimization.winner(STAGE, [_trial(1.0, bad, 0.125)], [CHECK])


@pytest.mark.parametrize("cancel", [True, False])
def test_incomplete_search_does_not_publish_a_prior_pass(submit, control, tmp_path, cancel):
    options = [{KEY: 0.5}, {KEY: 1.0}, POLICY]
    jid = _restart(submit, control, bdf_restart_candidates=options)["job_id"]
    directory = jobs.directory(jid)
    run = _simulate(_attempt(0), _attempt(2, options[0]), _attempt(2, options[1]))

    def stop(code, **kwargs):
        if job_worker.execute_java.call_count == 3:
            if cancel:
                jobs.cancel_job(jid)
            else:
                raise RuntimeError("solver failed on trial 2")
        return run(code, **kwargs)

    job_worker.execute_java.side_effect = stop
    job_worker.main(jid, 1)
    result = jobs.get_job_status(jid)
    assert result["state"] == ("cancelled" if cancel else "failed")
    assert result["completed"] == 1 and result["can_resume"]
    assert not result.get("pending_restart_trials")
    assert [t["passed"] for t in result["failed_restart_trials"]] == [True]
    assert not any(directory.glob("attempt-1-stage-2-trial-*.mph"))
    assert not (tmp_path / "segmented.mph").exists()
