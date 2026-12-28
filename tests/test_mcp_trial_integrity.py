"""Offline integrity checks for fixed-step restart trials carried across worker attempts."""

from pathlib import Path

import pytest
from test_mcp_continue_search import _interrupt, _resume
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import HIGH, LOW, NAME

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
THIRD = {KEY: 0.75}


@pytest.fixture
def interrupted(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, THIRD])["job_id"]
    solve = _simulate(_attempt(0), _attempt(2, LOW, error=-1 / 8))
    stopped = _interrupt(jid, solve, 1)
    return jobs.directory(jid), stopped


def _refuses(d, error, **options):
    before = jobs.read(d)
    for preview in (True, False):
        result = jobs.resume_job(d.name, preflight_only=preview, **options)
        assert result.get("error_code") == error, result
        assert jobs.read(d) == before
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("new_rejection", [False, True])
def test_two_interruptions_retain_only_finished_trials(interrupted, new_rejection):
    d, initial = interrupted
    preview = _resume(d.name, initial, HIGH[KEY], 2)
    assert preview["max_steps_with_retries"] == 20
    worker = job_worker.execute_java
    simulate = _simulate(_attempt(2, HIGH, error=3 / 8))

    def cancel(code, **kwargs):
        if not new_rejection or worker.call_count == 2:
            raise job_worker.Cancelled
        return simulate(code, **kwargs)

    worker.side_effect = cancel
    job_worker.main(d.name, 2)
    second = jobs.read(d)
    assert second["state"] == "cancelled"
    assert second["checkpoints"] == initial["checkpoints"]
    trials = second["failed_restart_trials"]
    assert trials[:1] == initial["failed_restart_trials"]
    attempts = [1, 2] if new_rejection else [1]
    assert len(trials) == len(attempts)
    worker.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    options = dict(continue_restart_trials=True, timeout_sec=57)
    preview = jobs.resume_job(d.name, preflight_only=True, **options)
    choice = THIRD if new_rejection else HIGH
    ordinal = len(attempts) + 1
    assert preview["next_restart"]["next_candidate"] == choice
    assert preview["next_restart"]["next_trial"] == ordinal
    assert preview["expected_steps"] == 10
    assert preview["max_steps_with_retries"] == (4 - ordinal) * 10
    assert jobs.read(d) == second
    jobs.subprocess.Popen.assert_not_called()
    queued = jobs.resume_job(d.name, **options)
    assert queued["attempt"] == 3
    receipt = queued["restart_trial_resume"]
    assert receipt["attempts"] == attempts
    assert receipt["log_sha256"] == [
        jobs.compute_file_hash(d / f"attempt-{a}-stage-2-trial-{i}.log")
        for i, a in enumerate(attempts, 1)
    ]
    worker.side_effect = _simulate(_attempt(2, choice))
    job_worker.main(d.name, 3)
    done = jobs.read(d)
    assert done["state"] == "succeeded", done.get("error")
    seed, last = done["checkpoints"]
    worker.assert_called_once()
    assert worker.call_args.kwargs["source_model"] == Path(seed["path"])
    assert worker.call_args.kwargs["timeout_sec"] == 57
    assert Path(last["path"]) == d / f"attempt-3-stage-2-trial-{ordinal}.mph"
    assert last["restart_trial_resume"] == receipt and "restart_trial_resume" not in done
    assert last["restart_trials"][:-1] == trials and last["restart_trials"][-1]["passed"]
    assert jobs.read_checkpoint_series(d.name, 2, NAME)["accepted_trial"] == ordinal
    jobs.verify_accepted_results(done)
    jobs.verify_restart_logs(d, done)


@pytest.mark.parametrize("value", [0, 1, 1.0, "false", "true", None])
def test_continuation_requires_a_strict_boolean(interrupted, value):
    d, _ = interrupted
    _refuses(d, "INVALID_PARAMETER", continue_restart_trials=value)


@pytest.mark.parametrize("damage", ["error", "input", "choice", "ordinal", "step_count", "passed"])
def test_replay_rejects_edited_rejection_records(interrupted, damage):
    d, stopped = interrupted
    trial = stopped["failed_restart_trials"][0]
    if damage == "error":
        trial["errors"][0]["first_new_signed_error"] *= -1
    elif damage == "input":
        trial["input_sha256"] = "A" * 64
    elif damage == "choice":
        trial.update(HIGH)
    elif damage == "ordinal":
        stopped["stage_index"] = 1
    elif damage == "step_count":
        trial["logged_steps"] = float(trial["logged_steps"])
    else:
        trial["passed"] = 0
    jobs.write(d, stopped)
    _refuses(d, "MODEL_VALIDATION_FAILED", continue_restart_trials=True)


@pytest.mark.parametrize(
    "marker",
    [
        None,
        b"HYDRO_METRIC=",
        b"HYDRO_RESTART_VARIABLES_DT=0.5",
        b"1 1.375 0.125 ",
        b"HYDRO_SOLVER_BACKEND=cpu",
    ],
)
def test_replay_needs_complete_rejected_log(interrupted, marker):
    d, _ = interrupted
    log = d / "attempt-1-stage-2-trial-1.log"
    if marker is None:
        log.unlink()
    else:
        original = log.read_bytes()
        assert marker in original
        log.write_bytes(original.replace(marker, b"corrupt", 1))
    _refuses(d, "MODEL_VALIDATION_FAILED", continue_restart_trials=True)


def test_replay_checks_direct_node_count_against_active_routes(interrupted):
    d, _ = interrupted
    log = d / "attempt-1-stage-2-trial-1.log"
    original = log.read_bytes()
    assert b"direct_nodes=1" in original
    log.write_bytes(original.replace(b"direct_nodes=1", b"direct_nodes=2"))
    _refuses(d, "MODEL_VALIDATION_FAILED", continue_restart_trials=True)


@pytest.mark.parametrize("change", ["log", "peak", "future", "missing", "version"])
def test_first_rejection_is_bound_before_any_resume_request(interrupted, change):
    d, stopped = interrupted
    if change == "log":
        log = d / "attempt-1-stage-2-trial-1.log"
        log.write_bytes(log.read_bytes() + b"extra diagnostics\n")
    elif change == "peak":
        stopped["failed_restart_trials"][0]["peak_working_set_bytes"] = 123
    elif change == "future":
        stopped["plan"][1]["restart_choices"][1][KEY] = 0.875
    elif change == "missing":
        stopped.pop("restart_trial_evidence_sha256")
    else:
        stopped["restart_trial_evidence_version"] = True
    jobs.write(d, stopped)
    _refuses(d, "MODEL_VALIDATION_FAILED", continue_restart_trials=True)


def test_legacy_trials_are_rechecked_and_bound_when_queued(interrupted):
    d, stopped = interrupted
    stopped.pop("restart_trial_evidence_sha256")
    stopped.pop("restart_trial_evidence_version")
    jobs.write(d, stopped)
    _resume(d.name, stopped, HIGH[KEY], 2)
    queued = jobs.read(d)
    assert queued["restart_trial_evidence_version"] == 1
    assert (
        queued["restart_trial_evidence_sha256"] == queued["restart_trial_resume"]["evidence_sha256"]
    )
    job_worker.execute_java.side_effect = _simulate(_attempt(2, HIGH))
    job_worker.main(d.name, 2)
    done = jobs.read(d)
    assert done["state"] == "succeeded"
    assert (
        "restart_trial_evidence_sha256" not in done and "restart_trial_evidence_version" not in done
    )


@pytest.mark.parametrize("damage", ["ambiguous", "receipt"])
def test_worker_rejects_inconsistent_queued_trial_history_before_solving(interrupted, damage):
    d, stopped = interrupted
    _resume(d.name, stopped, HIGH[KEY], 2)
    queued = jobs.read(d)
    if damage == "receipt":
        queued.pop("restart_trial_resume")
    else:
        queued["pending_restart_trials"] = queued["failed_restart_trials"]
        queued["failed_restart_trials"] = [dict(queued["failed_restart_trials"][0], passed=True)]
    jobs.write(d, queued)
    job_worker.main(d.name, 2)
    failed = jobs.read(d)
    assert failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    job_worker.execute_java.assert_not_called()


def test_new_rejections_after_continuation_are_also_bound(interrupted):
    d, stopped = interrupted
    _resume(d.name, stopped, HIGH[KEY], 2)
    worker = job_worker.execute_java
    simulate = _simulate(_attempt(2, HIGH, error=3 / 8))

    def cancel(code, **kwargs):
        if worker.call_count == 2:
            raise job_worker.Cancelled
        return simulate(code, **kwargs)

    worker.side_effect = cancel
    job_worker.main(d.name, 2)
    assert len(jobs.read(d)["failed_restart_trials"]) == 2
    log = d / "attempt-2-stage-2-trial-2.log"
    log.write_bytes(log.read_bytes() + b"extra diagnostics\n")
    worker.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    _refuses(d, "MODEL_VALIDATION_FAILED", continue_restart_trials=True)


def test_nonretryable_shared_frame_error_hides_continuation_hint(submit, control):
    jid = _restart(
        submit,
        control,
        quality_checks=[dict(CHECK, max_seam_gap=0)],
        bdf_restart_candidates=[LOW, HIGH],
    )["job_id"]
    bad = _attempt(2, LOW, error=1 / 8)
    bad[1][0] += 1 / 8
    job_worker.execute_java.side_effect = _simulate(_attempt(0), bad)
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert status["recovery"]["restart_trials"] == {
        "completed_trials": 1,
        "next_trial": None,
        "remaining_trials": 0,
        "continue_available": False,
    }
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    _refuses(jobs.directory(jid), "MODEL_VALIDATION_FAILED", continue_restart_trials=True)


def test_later_stage_cannot_publish_after_previously_carried_log_changes(submit, control):
    jid = _restart(submit, control, checkpoint_every=1, bdf_restart_candidates=[LOW, HIGH])[
        "job_id"
    ]
    d = jobs.directory(jid)
    run = _simulate(_attempt(0, width=1), _attempt(1, LOW, width=1, error=-1 / 8))
    stopped = _interrupt(jid, run, 1)
    _resume(jid, stopped, HIGH[KEY], 1)
    solve = _simulate(
        _attempt(1, HIGH, width=1), _attempt(2, LOW, width=1), _attempt(3, LOW, width=1)
    )
    log = d / "attempt-1-stage-2-trial-1.log"

    def modify_after_commit(code, **kwargs):
        if job_worker.execute_java.call_count == 2:
            assert len(jobs.read(d)["checkpoints"]) == 2
            log.write_bytes(log.read_bytes() + b"changed\n")
        return solve(code, **kwargs)

    job_worker.execute_java.side_effect = modify_after_commit
    job_worker.main(jid, 2)
    failed = jobs.read(d)
    assert failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert not Path(failed["output_model"]).exists()
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    _refuses(d, "MODEL_VALIDATION_FAILED")


@pytest.mark.parametrize(
    "field, value", [("stage_index", 2.0), ("completed_trials", True), ("next_candidate", LOW)]
)
def test_receipt_verification_binds_types_and_next_choice(interrupted, field, value):
    d, initial = interrupted
    _resume(d.name, initial, HIGH[KEY], 2)
    job_worker.execute_java.side_effect = _simulate(_attempt(2, HIGH))
    job_worker.main(d.name, 2)
    result = jobs.read(d)
    assert result["state"] == "succeeded"
    result["checkpoints"][-1]["restart_trial_resume"][field] = value
    with pytest.raises(ModelValidationError):
        jobs.verify_restart_logs(d, result)
    with pytest.raises(ModelValidationError):
        jobs.verify_accepted_results(result)


@pytest.mark.parametrize("when", ["queued", "solving", "committed"])
def test_pinned_log_changes_block_reuse_even_if_metrics_are_identical(interrupted, when):
    d, initial = interrupted
    _resume(d.name, initial, HIGH[KEY], 2)
    log = d / "attempt-1-stage-2-trial-1.log"
    original = log.read_bytes()
    solve = _simulate(_attempt(2, HIGH))

    def run(code, **kwargs):
        result = solve(code, **kwargs)
        if when == "solving":
            log.write_bytes(original + b"changed\n")
        return result

    job_worker.execute_java.side_effect = run
    if when == "queued":
        log.write_bytes(original + b"changed\n")
    job_worker.main(d.name, 2)
    result = jobs.read(d)
    if when == "committed":
        assert result["state"] == "succeeded", result.get("error")
        jobs.verify_restart_logs(d, result)
        log.write_bytes(original + b"changed\n")
        with pytest.raises(ModelValidationError):
            jobs.verify_restart_logs(d, result)
    else:
        assert result["state"] == "failed" and result["job_error_code"] == "MODEL_VALIDATION_FAILED"
        assert result["checkpoints"] == initial["checkpoints"]
        assert not Path(result["output_model"]).exists()
        assert job_worker.execute_java.call_count == (0 if when == "queued" else 1)
        jobs.subprocess.Popen.reset_mock()
        job_worker.execute_java.reset_mock()
        _refuses(d, "MODEL_VALIDATION_FAILED", continue_restart_trials=True)
