"""Inspect a terminal quality rejection without making it eligible for reuse."""

import pytest
from test_mcp_continue_search import _interrupt, _resume
from test_mcp_extend_restart_search import _reject
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import HIGH, LOW, NAME, POLICY

from hydro_disturb_bench.mcp import adaptive_restart, job_worker, jobs

submit = _submit
control = _control


def _terminal(submit, control, *, seam=False, remaining=False, resumed=False):
    # LOW violates only the first-new-frame reference limit. HIGH additionally
    # violates the pressure ceiling or the seam limit and must stop the search.
    check = dict(CHECK, max_seam_gap=0) if seam else dict(CHECK, max=1.75)
    choices = [LOW, HIGH, {KEY: 1.5}] if remaining else [LOW, HIGH]
    jid = _restart(submit, control, quality_checks=[check], bdf_restart_candidates=choices)[
        "job_id"
    ]
    prefix = [_attempt(0), _attempt(2, LOW, error=-1 / 8)]
    last = _attempt(2, HIGH, error=3 / 8)
    if seam:
        last[1][0] += 1 / 8
    if resumed:
        stopped = _interrupt(jid, _simulate(*prefix), 1)
        _resume(jid, stopped, HIGH[KEY], len(choices) - 1)
        failed = _reject(jid, _simulate(last), attempt=2)
    else:
        failed = _reject(jid, _simulate(*prefix, last))
    assert len(failed["failed_restart_trials"]) == 2 and failed["restart_trial_evidence_sha256"]
    quality = failed["failed_quality"]
    reasons = {f["reason"] for f in quality["checks"][0]["failures"]}
    assert {
        "max_abs_error",
        "max_first_new_error",
        "max_seam_gap" if seam else "above_max",
    } <= reasons
    assert not adaptive_restart.retryable(quality)
    return failed


def _unchanged(failed):
    assert jobs.read(jobs.directory(failed["job_id"])) == failed
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("finite", [True, False], ids=["ceiling", "nonfinite"])
def test_first_trial_can_terminate_the_search_but_only_finite_measurements_are_readable(
    submit, control, finite
):
    jid = _restart(
        submit, control, quality_checks=[dict(CHECK, max=1.75)], bdf_restart_candidates=[HIGH, LOW]
    )["job_id"]
    error = 3 / 8 if finite else float("nan")
    failed = _reject(jid, _simulate(_attempt(0), _attempt(2, HIGH, error=error)))
    assert len(failed["failed_restart_trials"]) == 1 and failed["restart_trial_evidence_sha256"]
    page = jobs.read_restart_trial_series(jid, 2, 1, NAME)
    if finite:
        assert page["accepted"] is False and page["passed"] is False
    else:
        assert page["status"] == "ERROR" and "rows" not in page
    _unchanged(failed)


@pytest.mark.parametrize("seam", [False, True], ids=["ceiling", "seam"])
@pytest.mark.parametrize("remaining", [False, True], ids=["exhausted", "candidate-left"])
@pytest.mark.parametrize("resumed", [False, True], ids=["one-attempt", "continued"])
def test_terminal_group_is_readable_but_cannot_feed_another_search(
    submit, control, seam, remaining, resumed
):
    failed = _terminal(submit, control, seam=seam, remaining=remaining, resumed=resumed)
    jid = failed["job_id"]
    for trial in (2, 1):
        page = jobs.read_restart_trial_series(jid, 2, trial, NAME, offset=1, limit=1)
        assert page["status"] == "SUCCESS", page
        assert page["accepted"] is False and page["passed"] is False
    recovery = jobs.get_job_status(jid)["recovery"]
    assert recovery["restart_trials"]["continue_available"] is False
    assert not recovery.get("restart_search_extensions")
    # The two signed errors bracket zero. A valid extension would otherwise
    # be available on exhaustion, or continuation with the unused candidate.
    for options in (dict(continue_restart_trials=True), dict(extend_restart_search=POLICY)):
        for preview in (True, False):
            result = jobs.resume_job(jid, preflight_only=preview, **options)
            assert result["status"] == "ERROR", result
    _unchanged(failed)


@pytest.mark.parametrize(
    "damage",
    [
        "missing_quality",
        "passed",
        "reason",
        "reference",
        "digest",
        "cancelled",
        "interrupted",
        "error_code",
        "earlier_log",
        "terminal_log",
    ],
)
def test_damaged_terminal_evidence_blocks_both_the_last_and_earlier_pages(submit, control, damage):
    failed = _terminal(submit, control)
    jid = failed["job_id"]
    d = jobs.directory(jid)
    assert jobs.read_restart_trial_series(jid, 2, 2, NAME)["status"] == "SUCCESS"
    if damage in ("earlier_log", "terminal_log"):
        index = 1 if damage == "earlier_log" else 2
        path = d / f"attempt-1-stage-2-trial-{index}.log"
        # Leave all solver steps, summary markers and measured values intact.
        path.write_bytes(path.read_bytes() + b"changed after rejection\n")
    else:
        quality = failed["failed_quality"]
        if damage == "missing_quality":
            del failed["failed_quality"]
        elif damage == "passed":
            quality["passed"] = True
        elif damage == "reason":
            quality["checks"][0]["failures"].pop(0)
        elif damage == "reference":
            quality["checks"][0]["reference"]["first_new_signed_error"] *= -1
        elif damage == "digest":
            quality["series_sha256"] = "0" * 64
        elif damage == "error_code":
            failed["job_error_code"] = "SOLVER_FAILED"
        else:
            failed["state"] = damage
        with jobs.control(d):
            jobs.write(d, failed)
    for trial in (1, 2):
        result = jobs.read_restart_trial_series(jid, 2, trial, NAME)
        assert result["status"] == "ERROR" and "rows" not in result, result
    _unchanged(failed)
