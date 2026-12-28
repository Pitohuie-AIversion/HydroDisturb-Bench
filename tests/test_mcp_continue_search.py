"""Offline restart searches across interrupted worker attempts."""

from pathlib import Path

import pytest
from test_adaptive_restart import H, _segment
from test_adaptive_restart import queue as _queue
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, MARKER, _attempt, _restart, _simulate
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import BISECT, HIGH, LOW, MINIMIZE, NAME, POLICY
from test_mcp_restart_variables import _simulate as _adaptive_solver

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
queue = _queue


def _interrupt(jid, solve, completed):
    """Cancel the trial immediately following the seed and completed measurements."""
    worker = job_worker.execute_java

    def interrupted(code, **kwargs):
        if worker.call_count == completed + 2:
            raise job_worker.Cancelled
        return solve(code, **kwargs)

    worker.side_effect = interrupted
    job_worker.main(jid, 1)
    stopped = jobs.read(jobs.directory(jid))
    assert stopped["state"] == "cancelled", stopped.get("error")
    assert len(stopped["checkpoints"]) == 1
    assert len(stopped["failed_restart_trials"]) == completed
    worker.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    return stopped


def _resume(jid, stopped, expected, remaining):
    count = len(stopped["failed_restart_trials"])
    preview = jobs.resume_job(jid, continue_restart_trials=True, preflight_only=True)
    assert preview["preflight"]["ready"], preview
    info = preview["next_restart"]
    assert info["completed_trials"] == count and info["next_trial"] == count + 1
    assert info["remaining_trials"] == remaining and info["max_trials"] == count + remaining
    assert info["next_candidate"] == {KEY: expected}
    assert jobs.read(jobs.directory(jid)) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
    assert jobs.resume_job(jid, continue_restart_trials=True)["attempt"] == 2
    return preview


def test_recovery_reports_remaining_restart_trials(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, BISECT])["job_id"]
    solve = _simulate(_attempt(0), _attempt(2, LOW, error=-1 / 8), _attempt(2, HIGH, error=3 / 8))
    _interrupt(jid, solve, 2)
    recovery = jobs.get_job_status(jid)["recovery"]
    assert "restart_search_extensions" not in recovery
    assert recovery["restart_trials"] == {
        "completed_trials": 2,
        "next_trial": 3,
        "remaining_trials": 2,
        "continue_available": True,
    }


@pytest.mark.parametrize(
    ("policy", "third", "fourth"), [(BISECT, 0.75, 0.625), (POLICY, 0.625, 0.53125)]
)
def test_continue_after_an_adaptive_proposal_rebuilds_the_narrower_bracket(
    submit, control, policy, third, fourth
):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, policy])["job_id"]
    solve = _simulate(
        _attempt(0),
        _attempt(2, LOW, error=-1 / 8),
        _attempt(2, HIGH, error=3 / 8),
        _attempt(2, {KEY: third}, error=3 / 8),
    )
    stopped = _interrupt(jid, solve, 3)
    preview = _resume(jid, stopped, fourth, 1)
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == 10
    worker = job_worker.execute_java
    worker.side_effect = _simulate(_attempt(2, {KEY: fourth}, error=-1 / 16))
    job_worker.main(jid, 2)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    seed, cp = done["checkpoints"]
    worker.assert_called_once()
    assert seed == stopped["checkpoints"][0]
    assert worker.call_args.kwargs["source_model"] == Path(seed["path"])
    assert Path(cp["path"]).name == "attempt-2-stage-2-trial-4.mph"
    assert cp["restart_trials"][:3] == stopped["failed_restart_trials"]
    assert [t[KEY] for t in cp["restart_trials"]] == [0.5, 1.0, third, fourth]
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page["accepted_trial"] == 4 and page["rows"][0]["signed_error"] == -1 / 16


def test_continued_minimization_keeps_global_winner_ordinal(submit, control):
    policy = dict(MINIMIZE, max_trials=2)
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, policy])["job_id"]
    solve = _simulate(_attempt(0), _attempt(2, LOW, error=-1 / 8), _attempt(2, HIGH, error=3 / 8))
    stopped = _interrupt(jid, solve, 2)
    preview = _resume(jid, stopped, 0.75, 2)
    assert preview["expected_steps"] == 10 and preview["max_steps_with_retries"] == 20
    job_worker.execute_java.side_effect = _simulate(
        _attempt(2, {KEY: 0.75}, error=1 / 32), _attempt(2, {KEY: 0.625}, error=1 / 16)
    )
    job_worker.main(jid, 2)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    cp = done["checkpoints"][-1]
    assert cp["restart_trials"][:2] == stopped["failed_restart_trials"]
    assert [t["passed"] for t in cp["restart_trials"]] == [False, False, True, True]
    assert cp["accepted_trial"] == 3 and cp[KEY] == 0.75
    assert Path(cp["path"]).name == "attempt-2-stage-2-trial-3.mph"
    assert job_worker.execute_java.call_count == 2
    jobs.verify_accepted_results(done)
    jobs.verify_restart_logs(jobs.directory(jid), done)


def test_capped_interpolation_resets_the_search_at_the_next_checkpoint(queue):
    jid = queue(bdf_restart_candidates=[LOW, {KEY: 2.0}, HIGH, POLICY])["job_id"]
    solve = _adaptive_solver(
        (_segment(0), ""),
        (_segment(6, error=0.125), f"{MARKER}0.5\n"),
        (_segment(6, error=-0.125), f"{MARKER}2.0\n"),
        (_segment(6, error=0.375), f"{MARKER}1.0\n"),
    )
    stopped = _interrupt(jid, solve, 3)
    preview = _resume(jid, stopped, 1.75, 2)
    assert preview["max_step_s"] == H and "max_steps_with_retries" not in preview
    job_worker.execute_java.side_effect = _adaptive_solver(
        (_segment(6), f"{MARKER}1.75\n"), (_segment(12), f"{MARKER}0.5\n")
    )
    job_worker.main(jid, 2)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    seed, middle, final = done["checkpoints"]
    assert middle["restart_trials"][:3] == stopped["failed_restart_trials"]
    assert middle["max_step_s"] == final["max_step_s"] == H
    assert [t[KEY] for t in final["restart_trials"]] == [0.5]
    assert "restart_trial_resume" not in final
    assert [jobs.read_checkpoint_series(jid, i, NAME)["accepted_trial"] for i in (2, 3)] == [4, 1]
    assert [c.kwargs["source_model"] for c in job_worker.execute_java.call_args_list] == [
        Path(seed["path"]),
        Path(middle["path"]),
    ]


@pytest.mark.parametrize("case", ["exhausted", "no_bracket", "pending_winner"])
def test_continuation_refuses_finished_searches_and_uncommitted_passes(submit, control, case):
    policy = MINIMIZE if case == "pending_winner" else dict(POLICY, max_trials=1)
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, policy])["job_id"]
    if case == "pending_winner":
        stopped = _interrupt(jid, _simulate(_attempt(0), _attempt(2, LOW, error=1 / 32)), 1)
        assert stopped["failed_restart_trials"][0]["passed"]
        expected = "MODEL_VALIDATION_FAILED"
    else:
        attempts = [_attempt(0), _attempt(2, LOW, error=-1 / 8)]
        if case == "exhausted":
            attempts.extend(
                [_attempt(2, HIGH, error=3 / 8), _attempt(2, {KEY: 0.625}, error=3 / 8)]
            )
        else:
            attempts.append(_attempt(2, HIGH, error=-3 / 8))
        job_worker.execute_java.side_effect = _simulate(*attempts)
        job_worker.main(jid, 1)
        stopped = jobs.read(jobs.directory(jid))
        assert stopped["job_error_code"] == "RESULT_QUALITY_FAILED"
        assert len(stopped["failed_restart_trials"]) == len(attempts) - 1
        jobs.subprocess.Popen.reset_mock()
        job_worker.execute_java.reset_mock()
        expected = "INVALID_PARAMETER"
    recovery = jobs.get_job_status(jid)["recovery"]
    assert recovery["restart_trials"] == {
        "completed_trials": len(stopped["failed_restart_trials"]),
        "next_trial": None,
        "remaining_trials": 0,
        "continue_available": False,
    }
    if case == "exhausted":
        assert recovery["restart_search_extensions"] == [dict(POLICY, max_trials=3)]
    else:
        assert "restart_search_extensions" not in recovery
    for preview in (True, False):
        result = jobs.resume_job(jid, continue_restart_trials=True, preflight_only=preview)
        assert result.get("error_code") == expected, result
        assert jobs.read(jobs.directory(jid)) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
