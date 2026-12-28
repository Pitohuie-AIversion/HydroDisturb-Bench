"""Offline public reads of checkpoints that reused previous attempts' rejected trials."""

import base64
import struct
from pathlib import Path

import pytest
from test_mcp_continue_search import _interrupt, _resume
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import PRESSURE
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import HIGH, LOW, NAME

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control


def _start(submit, control, destination, *, resume):
    """Reject stage 2 trial 1, accept trial 2, then commit two ordinary downstream stages."""
    jid = _restart(
        submit,
        control,
        output_model=str(destination),
        checkpoint_every=1,
        bdf_restart_candidates=[LOW, HIGH],
    )["job_id"]
    prefix = [_attempt(0, width=1), _attempt(1, LOW, width=1, error=-1 / 8)]
    suffix = [_attempt(1, HIGH, width=1), _attempt(2, LOW, width=1), _attempt(3, LOW, width=1)]
    if resume:
        stopped = _interrupt(jid, _simulate(*prefix), 1)
        _resume(jid, stopped, HIGH[KEY], 1)
    return (
        jobs.directory(jid),
        2 if resume else 1,
        _simulate(*(suffix if resume else prefix + suffix)),
    )


def _complete(submit, control, destination, *, resume):
    d, attempt, solve = _start(submit, control, destination, resume=resume)
    job_worker.execute_java.side_effect = solve
    job_worker.main(d.name, attempt)
    result = jobs.read(d)
    assert result["state"] == "succeeded", result.get("error")
    assert len(result["checkpoints"]) == 4
    assert [cp["index"] for cp in result["checkpoints"] if "restart_trial_resume" in cp] == (
        [2] if resume else []
    )
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("A read must not launch a solve")
    jobs.subprocess.Popen.reset_mock()
    return d


@pytest.fixture
def resumed(submit, control, tmp_path):
    return _complete(submit, control, tmp_path / "resumed.mph", resume=True)


def _damage(directory, damage):
    log = directory / "attempt-1-stage-2-trial-1.log"
    if damage == "missing":
        log.unlink()
    else:
        # Preserve every measurement, solver marker and time step in the original log.
        log.write_bytes(log.read_bytes() + b"unexpected trailing bytes\n")


def _blocked(result):
    assert result["status"] == "ERROR" and result["error_code"] == "MODEL_VALIDATION_FAILED", result
    assert not {"rows", "runs", "within_tolerance"}.intersection(result)
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("index", [2, 4], ids=["resumed", "downstream"])
@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_every_page_rechecks_the_carried_log_before_reporting_values(resumed, index, damage):
    before = jobs.read(resumed)
    first = jobs.read_checkpoint_series(resumed.name, index, NAME, limit=1)
    assert first["status"] == "SUCCESS" and first["next_offset"] == 1
    assert first["rows"][0]["value"] == PRESSURE[index - 1]
    assert first["accepted_trial"] == (2 if index == 2 else 1)
    _damage(resumed, damage)
    _blocked(jobs.read_checkpoint_series(resumed.name, index, NAME, offset=1, limit=1))
    assert jobs.read(resumed) == before


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_restart_accuracy_rechecks_carried_log_even_for_a_single_job(resumed, damage):
    args = ([resumed.name], NAME, 0.0, 0.0, 0.0)
    report = jobs.assess_restart_accuracy(*args)
    assert report["status"] == "SUCCESS" and report["within_tolerance"], report
    assert report["runs"][0]["compared_frames"] == 8
    _damage(resumed, damage)
    _blocked(jobs.assess_restart_accuracy(*args))


@pytest.mark.parametrize("damage", ["changed", "missing"])
@pytest.mark.parametrize("repeatability", [False, True], ids=["compare", "repeatability"])
def test_comparisons_check_both_jobs_and_only_require_pinned_rejections(
    resumed, submit, control, tmp_path, repeatability, damage
):
    ordinary = _complete(submit, control, tmp_path / "ordinary.mph", resume=False)
    # A one-attempt search has no cross-attempt dependency on this discarded trial.
    _damage(ordinary, "missing")

    def compare():
        if repeatability:
            return jobs.assess_solver_repeatability([resumed.name, ordinary.name], NAME, 0.0)
        return jobs.compare_solver_runs(ordinary.name, resumed.name, NAME, 0.0)

    report = compare()
    assert report["status"] == "SUCCESS" and report["within_tolerance"], report
    _damage(resumed, damage)
    _blocked(compare())


def _change_metric(d, index):
    """Keep the log parseable and change only one finite pressure value."""
    cp = jobs.read(d)["checkpoints"][index - 1]
    path = Path(cp["path"]).with_suffix(".log")
    original = path.read_bytes()
    old = base64.b64encode(struct.pack(">dd", PRESSURE[index - 1], PRESSURE[index]))
    new = base64.b64encode(struct.pack(">dd", PRESSURE[index - 1], PRESSURE[index] + 1 / 64))
    assert original.count(old) == 1
    path.write_bytes(original.replace(old, new))
    return path, original


def _reject_recovery(d):
    before = jobs.read(d)
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    for preview in (True, False):
        _blocked(jobs.resume_job(d.name, preflight_only=preview))
        assert jobs.read(d) == before


@pytest.mark.parametrize(
    ("resume", "index"),
    [(True, 2), (True, 1), (False, 1)],
    ids=["resumed-winner", "upstream-of-resume", "uninterrupted"],
)
def test_final_publication_rechecks_saved_metrics_and_publish_only_recovery(
    submit, control, tmp_path, resume, index
):
    output = tmp_path / "published.mph"
    d, attempt, solve = _start(submit, control, output, resume=resume)
    damaged = []

    def damage_while_solving_final_stage(code, **kwargs):
        result = solve(code, **kwargs)
        if len(jobs.read(d)["checkpoints"]) == 3:
            damaged.append(_change_metric(d, index))
        return result

    job_worker.execute_java.side_effect = damage_while_solving_final_stage
    job_worker.main(d.name, attempt)
    ((log, original),) = damaged
    stopped = jobs.get_job_status(d.name)
    assert stopped["state"] == "failed" and stopped["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert stopped["completed"] == 4 and stopped["recovery"]["publish_only"]
    assert not output.exists()
    _reject_recovery(d)

    log.write_bytes(original)
    assert jobs.resume_job(d.name)["attempt"] == attempt + 1
    job_worker.main(d.name, attempt + 1)
    assert jobs.get_job_status(d.name)["state"] == "succeeded"
    assert output.is_file()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("index", [1, 2], ids=["upstream", "resumed-winner"])
def test_recovery_of_unfinished_job_rechecks_saved_metrics_before_launch(
    submit, control, tmp_path, index
):
    output = tmp_path / "unfinished.mph"
    d, attempt, solve = _start(submit, control, output, resume=True)

    def stop_after_resumed_checkpoint(code, **kwargs):
        if len(jobs.read(d)["checkpoints"]) == 2:
            raise job_worker.Cancelled
        return solve(code, **kwargs)

    job_worker.execute_java.side_effect = stop_after_resumed_checkpoint
    job_worker.main(d.name, attempt)
    stopped = jobs.get_job_status(d.name)
    assert stopped["state"] == "cancelled" and stopped["completed"] == 2
    assert not output.exists()
    log, original = _change_metric(d, index)
    _reject_recovery(d)

    log.write_bytes(original)
    assert jobs.resume_job(d.name)["attempt"] == attempt + 1
    job_worker.execute_java.side_effect = solve
    job_worker.main(d.name, attempt + 1)
    assert jobs.get_job_status(d.name)["state"] == "succeeded"
    assert output.is_file() and job_worker.execute_java.call_count == 2
