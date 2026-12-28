"""Read rejected restart measurements from the simulated worker's private logs."""

import pytest
from test_adaptive_restart import GRID, _segment
from test_adaptive_restart import queue as _queue
from test_fixed_bdf import fixed
from test_mcp_continue_search import _interrupt, _resume
from test_mcp_extend_restart_search import _reject
from test_mcp_extend_restart_search import exhausted as _exhausted
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import HIGH, LOW, MINIMIZE, NAME

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
exhausted = _exhausted
queue = _queue


def _blocked(result, code="MODEL_VALIDATION_FAILED"):
    assert result["status"] == "ERROR" and result["error_code"] == code, result
    assert "rows" not in result and "_full_response" not in result


def _unchanged(job):
    assert jobs.read(jobs.directory(job["job_id"])) == job
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(("trial", "error"), [(1, 3 / 8), (2, -1 / 8)])
def test_pages_include_the_seam_and_use_trial_order_and_global_reference(exhausted, trial, error):
    jid = exhausted["job_id"]
    assert not list(jobs.directory(jid).glob("*-stage-2-trial-*.mph"))
    rows = []
    for offset, count, cursor in [(0, 2, 2), (2, 1, None), (8, 0, None)]:
        page = jobs.read_restart_trial_series(jid, 2, trial, NAME, offset, 2)
        assert page["status"] == "SUCCESS", page
        assert page["job_id"] == jid and page["stage_index"] == 2 and page["trial_index"] == trial
        assert page["accepted"] is False and page["passed"] is False
        assert page["shared_first_frame"] and page["first_new_frame"] == 2
        assert page["attempt"] == 1 and page[KEY] == (HIGH if trial == 1 else LOW)[KEY]
        assert page["fixed_step_verified"] and page["bdf_fixed_step_s"] == DT
        assert page["bdf1_startup_steps"] == 2 and page["bdf2_steps"] == 8
        log = jobs.directory(jid) / f"attempt-1-stage-2-trial-{trial}.log"
        assert page["trial_log_sha256"] == jobs.compute_file_hash(log)
        assert page["reference_job_id"] == exhausted["reference_job_id"]
        assert page["reference_series_sha256"] == exhausted["reference"]["series_sha256"]
        assert page["input_sha256"] == exhausted["checkpoints"][0]["sha256"]
        assert page["metric_name"] == NAME and page["unit"] == "Pa"
        assert page["total"] == 3 and page["offset"] == offset
        assert page["returned"] == len(page["rows"]) == count and page["next_offset"] == cursor
        rows.extend(page["rows"])
    assert rows == [
        dict(
            frame=i + 1,
            global_frame=i + 3,
            time_s=TIMES[i + 2],
            value=PRESSURE[i + 2] + delta,
            reference_value=PRESSURE[i + 2],
            signed_error=delta,
            solver_step=(0, 4, 10)[i],
            bdf_order=None if not i else 2,
        )
        for i, delta in enumerate((0, error, 0))
    ]
    _blocked(jobs.read_checkpoint_series(jid, 2, NAME), "INVALID_PARAMETER")
    _unchanged(exhausted)


def test_saved_startup_frame_is_bdf1_at_the_last_startup_step(submit, tmp_path):
    grid = [*TIMES[:3], TIMES[2] + 2 * DT, TIMES[-1]]
    ref = fixed(
        submit,
        output_model=str(tmp_path / "continuous.mph"),
        time_points_s=grid,
        checkpoint_every=4,
    )["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver((grid, PRESSURE))
    job_worker.main(ref, 1)
    jid = _restart(submit, ref, time_points_s=grid, bdf_restart_candidates=[HIGH, LOW])["job_id"]
    trials = []
    for choice, error in [(HIGH, 3 / 8), (LOW, -1 / 8)]:
        _, values, marker = _attempt(2, choice, error=error)
        trials.append((grid[2:], values, marker))
    _reject(jid, _simulate(_attempt(0), *trials))
    page = jobs.read_restart_trial_series(jid, 2, 1, NAME, offset=1)
    assert [(row["solver_step"], row["bdf_order"]) for row in page["rows"]] == [(2, 1), (10, 2)]


def test_adaptive_step_rejection_reports_a_late_peak_without_inventing_step_numbers(queue):
    jid = queue()["job_id"]
    failed = _reject(jid, _solver(_segment(0), _segment(6, 4, -3 / 8), _segment(6, 2, 1 / 8)))
    page = jobs.read_restart_trial_series(jid, 2, 1, NAME, offset=2, limit=3)
    assert page["status"] == "SUCCESS" and page["next_offset"] == 5, page
    assert "bdf_fixed_step_s" not in page
    assert [row["time_s"] for row in page["rows"]] == GRID[8:11]
    assert [row["signed_error"] for row in page["rows"]] == [0, -3 / 8, 0]
    assert all("solver_step" not in row and "bdf_order" not in row for row in page["rows"])
    _unchanged(failed)


def test_invalid_queries_never_return_partial_data(exhausted):
    jid = exhausted["job_id"]
    bad = {
        "stage_index": (True, 2.0, 0, 1, 3),
        "trial_index": (True, 1.0, -1, 0, 3),
        "metric_name": ("", "other", "../pressure_drop", None),
        "offset": (False, -1, 1.0),
        "limit": (True, 0, 257, 2.0),
    }
    for key, values in bad.items():
        for value in values:
            params = {"stage_index": 2, "trial_index": 1, "metric_name": NAME, key: value}
            _blocked(jobs.read_restart_trial_series(jid, **params), "INVALID_PARAMETER")
    assert jobs.read_restart_trial_series(jid, 2, 1, NAME, limit=256)["returned"] == 3
    _unchanged(exhausted)


def test_continuation_reads_the_original_log_for_each_attempt_only_after_stopping(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH])["job_id"]
    stopped = _interrupt(jid, _simulate(_attempt(0), _attempt(2, LOW, error=-1 / 8)), 1)
    first = jobs.read_restart_trial_series(jid, 2, 1, NAME)
    assert first["rows"][1]["signed_error"] == -1 / 8
    _unchanged(stopped)
    _resume(jid, stopped, HIGH[KEY], 1)
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME), "INVALID_PARAMETER")
    failed = _reject(jid, _simulate(_attempt(2, HIGH, error=3 / 8)), attempt=2)
    old = jobs.read_restart_trial_series(jid, 2, 1, NAME)
    new = jobs.read_restart_trial_series(jid, 2, 2, NAME, offset=1, limit=1)
    assert old["attempt"] == 1 and new["attempt"] == 2
    assert old["rows"] == first["rows"]
    assert new["rows"][0]["signed_error"] == 3 / 8
    assert old["input_sha256"] == new["input_sha256"] == failed["checkpoints"][0]["sha256"]
    # The second trial depends on the evidence from the previous worker.
    (jobs.directory(jid) / "attempt-1-stage-2-trial-1.log").unlink()
    _blocked(jobs.read_restart_trial_series(jid, 2, 2, NAME))
    _unchanged(failed)


def test_only_the_uncommitted_stage_is_readable(submit, control):
    jid = _restart(submit, control, checkpoint_every=1, bdf_restart_candidates=[LOW, HIGH])[
        "job_id"
    ]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0, width=1),
        _attempt(1, LOW, width=1, error=-1 / 8),
        _attempt(1, HIGH, width=1),
        _attempt(2, LOW, width=1, error=-1 / 8),
        _attempt(2, HIGH, width=1, error=3 / 8),
    )
    job_worker.main(jid, 1)
    failed = jobs.read(jobs.directory(jid))
    assert failed["state"] == "failed" and len(failed["checkpoints"]) == 2, failed.get("error")
    assert jobs.read_checkpoint_series(jid, 2, NAME)["accepted_trial"] == 2
    for trial in (1, 2):
        _blocked(jobs.read_restart_trial_series(jid, 2, trial, NAME), "INVALID_PARAMETER")
    page = jobs.read_restart_trial_series(jid, 3, 1, NAME)
    assert page["input_sha256"] == failed["checkpoints"][1]["sha256"]
    assert [row["global_frame"] for row in page["rows"]] == [3, 4]
    assert page["rows"][1]["signed_error"] == -1 / 8


def test_pending_minimization_winner_is_not_a_rejected_trial(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, MINIMIZE])["job_id"]
    stopped = _interrupt(jid, _simulate(_attempt(0), _attempt(2, LOW, error=1 / 32)), 1)
    assert stopped["failed_restart_trials"][0]["passed"] is True
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME))
    _unchanged(stopped)


def test_no_candidates_does_not_expose_a_failed_quality_trace(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=None)["job_id"]
    job_worker.execute_java.side_effect = _simulate(_attempt(0), _attempt(2, error=3 / 8))
    job_worker.main(jid, 1)
    failed = jobs.read(jobs.directory(jid))
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED" and not failed.get(
        "failed_restart_trials"
    )
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME), "INVALID_PARAMETER")


@pytest.mark.parametrize("state", ["running", "cancelling", "publishing"])
def test_active_jobs_cannot_expose_trial_logs(exhausted, state):
    jid = exhausted["job_id"]
    jobs.write(jobs.directory(jid), exhausted, state=state)
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME), "INVALID_PARAMETER")
    _unchanged(exhausted)


def test_interrupted_job_must_have_finalized_its_pending_trials(exhausted):
    jid = exhausted["job_id"]
    d = jobs.directory(jid)
    jobs.write(
        d, exhausted, state="interrupted", pending_restart_trials=exhausted["failed_restart_trials"]
    )
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME), "INVALID_PARAMETER")
    _unchanged(exhausted)
    jobs.write(d, exhausted, pending_restart_trials=None)
    assert jobs.read_restart_trial_series(jid, 2, 1, NAME)["rows"][1]["signed_error"] == 3 / 8
    _unchanged(exhausted)


@pytest.mark.parametrize("damage", ["missing", "appended", "other_trial", "reference"])
def test_every_page_revalidates_log_evidence(exhausted, control, damage):
    jid = exhausted["job_id"]
    d = jobs.directory(jid)
    assert jobs.read_restart_trial_series(jid, 2, 1, NAME, limit=1)["next_offset"] == 1
    if damage == "reference":
        (jobs.directory(control) / "attempt-1-stage-1.log").unlink()
    elif damage == "other_trial":
        (d / "attempt-1-stage-2-trial-2.log").unlink()
    else:
        path = d / "attempt-1-stage-2-trial-1.log"
        if damage == "missing":
            path.unlink()
        else:
            # All original markers and measurements remain valid.
            path.write_bytes(path.read_bytes() + b"unexpected trailing bytes\n")
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME, offset=1, limit=1))
    _unchanged(exhausted)


@pytest.mark.parametrize(
    "damage", ["legacy", "receipt", "version", "input", "error", "choice", "passed"]
)
def test_corrupt_trial_receipts_or_summaries_fail_closed(exhausted, damage):
    jid = exhausted["job_id"]
    trial = exhausted["failed_restart_trials"][0]
    if damage == "legacy":
        exhausted.pop("restart_trial_evidence_sha256")
        exhausted.pop("restart_trial_evidence_version")
    elif damage == "receipt":
        exhausted["restart_trial_evidence_sha256"] = "0" * 64
    elif damage == "version":
        exhausted["restart_trial_evidence_version"] = True
    elif damage == "input":
        trial["input_sha256"] = "0" * 64
    elif damage == "error":
        trial["errors"][0]["first_new_signed_error"] *= -1
    elif damage == "choice":
        trial[KEY] = LOW[KEY]
    else:
        trial["passed"] = True
    jobs.write(jobs.directory(jid), exhausted)
    _blocked(jobs.read_restart_trial_series(jid, 2, 1, NAME))
    _unchanged(exhausted)
