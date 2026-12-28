"""Offline worker tests for choosing a verified restart other than the final trial."""

from pathlib import Path

import pytest
from test_adaptive_restart import H, _segment
from test_adaptive_restart import queue as _queue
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
POLICY = {"minimize_restart_error": DROP["name"], "max_trials": 0}
OPTIONS = [{KEY: 0.25}, {KEY: 0.5}, {KEY: 0.75}]


def _distinct_models(simulate):
    """Ensure that publishing the wrong candidate cannot accidentally match the hash."""

    def run(code, **kwargs):
        result = simulate(code, **kwargs)
        path = kwargs["output_model"]
        with path.open("ab") as output:
            output.write(path.stem.encode("ascii"))
        result["output_sha256"] = jobs.compute_file_hash(path)
        return result

    return run


def _fixed_job(submit, control, errors):
    options = OPTIONS[: len(errors)]
    jid = _restart(submit, control, bdf_restart_candidates=[*options, POLICY])["job_id"]
    attempts = [_attempt(0)]
    for choice, (first, end) in zip(options, errors, strict=True):
        trial = _attempt(2, choice, error=first)
        trial[1][-1] += end
        attempts.append(trial)
    job_worker.execute_java.side_effect = _distinct_models(_simulate(*attempts))
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded", job.get("error")
    return job


@pytest.mark.parametrize(
    ("errors", "winner"),
    [
        # Limits are 1/16 for the first new frame and 1/4 across all frames.
        # Scores 1, 1/2, 3/4. Neither single error identifies the winner.
        ([(1 / 128, 1 / 4), (-1 / 32, 1 / 8), (3 / 64, 1 / 16)], 2),
        ([(1 / 32, 1 / 8), (1 / 32, 1 / 16)], 2),
        ([(1 / 32, 1 / 8), (-1 / 64, 1 / 8)], 2),
        ([(-1 / 32, 1 / 8), (1 / 32, -1 / 8)], 1),
        ([(1 / 32, 1 / 8), (-1 / 8, 0), (1 / 64, 3 / 8)], 1),
    ],
    ids=["joint-score", "tie-peak", "tie-first", "tie-order", "later-rejections"],
)
def test_fixed_worker_publishes_the_selected_model_log_and_frames(
    submit, control, tmp_path, errors, winner
):
    job = _fixed_job(submit, control, errors)
    jid = job["job_id"]
    seed, cp = jobs.list_checkpoints(jid)["checkpoints"]
    assert "accepted_trial" not in seed and "restart_minimization" not in job["plan"][0]
    assert job["plan"][1]["restart_minimization"] == POLICY
    assert cp["accepted_trial"] == winner and cp[KEY] == OPTIONS[winner - 1][KEY]
    calls = job_worker.execute_java.call_args_list[1:]
    assert len(calls) == len(errors)
    for i, (call, t, (first, end)) in enumerate(
        zip(calls, cp["restart_trials"], errors, strict=True)
    ):
        peak = max(abs(first), abs(end))
        assert call.kwargs["source_model"] == Path(seed["path"])
        assert t["input_sha256"] == seed["sha256"] and t[KEY] == OPTIONS[i][KEY]
        assert t["fixed_step_verified"] and t["logged_steps"] == 10
        assert t["passed"] is (abs(first) <= 1 / 16 and peak <= 1 / 4)
        assert t["errors"][0]["first_new_signed_error"] == first
        assert t["errors"][0]["max_abs_error"] == peak
    selected = calls[winner - 1].kwargs["output_model"]
    assert selected == Path(cp["path"])
    assert Path(job["solver_log"]) == selected.with_suffix(".log")
    assert job["progress_file"] == selected.with_suffix(".log").name
    assert job.get("pending_restart_trials") is None
    assert [call.kwargs["output_model"].exists() for call in calls] == [
        i == winner for i in range(1, len(calls) + 1)
    ]
    receipt = cp["restart_trials"][winner - 1]
    assert receipt["output_sha256"] == cp["sha256"]
    assert receipt["series_sha256"] == cp["quality"]["series_sha256"]
    assert selected.read_bytes() == (tmp_path / "segmented.mph").read_bytes()
    assert jobs.compute_file_hash(selected) == job["output_sha256"] == cp["sha256"]
    jobs.verify_accepted_results(job)
    jobs.verify_restart_logs(jobs.directory(jid), job)
    page = jobs.read_checkpoint_series(jid, 2, DROP["name"], offset=1, limit=2)
    assert page["accepted_trial"] == winner and page[KEY] == cp[KEY]
    assert page["checkpoint_sha256"] == cp["sha256"] and page["next_offset"] is None
    assert tuple(r["signed_error"] for r in page["rows"]) == errors[winner - 1]


@pytest.mark.parametrize("damage", ["ordinal", "bool", "removed", "rebound", "trial", "log"])
def test_selected_trial_is_bound_and_verified_independently(submit, control, damage):
    job = _fixed_job(submit, control, [(1 / 64, 1 / 16), (1 / 32, 1 / 8)])
    jid = job["job_id"]
    directory = jobs.directory(jid)
    cp = job["checkpoints"][-1]
    assert cp["accepted_trial"] == 1
    if damage == "log":
        Path(cp["path"]).with_suffix(".log").unlink()
    elif damage == "trial":
        cp["restart_trials"][1]["errors"][0]["max_abs_error"] = 3 / 16
    elif damage == "removed":
        del cp["accepted_trial"]
    elif damage == "bool":
        cp["accepted_trial"] = True
        cp["acceptance_sha256"] = reference_run.acceptance_digest(job, cp)
    else:
        cp["accepted_trial"] = 2
        assert cp["acceptance_sha256"] != reference_run.acceptance_digest(job, cp)
        if damage == "rebound":
            cp[KEY] = OPTIONS[1][KEY]
            cp["acceptance_sha256"] = reference_run.acceptance_digest(job, cp)
    if damage != "log":
        with pytest.raises(ModelValidationError):
            jobs.verify_accepted_results(job)
        jobs.write(directory, job)
    page = jobs.read_checkpoint_series(jid, 2, DROP["name"])
    assert page["error_code"] == "MODEL_VALIDATION_FAILED" and "rows" not in page


def test_nonretryable_seam_failure_aborts_even_after_a_passing_trial(submit, control, tmp_path):
    jid = _restart(
        submit,
        control,
        bdf_restart_candidates=[*OPTIONS, POLICY],
        quality_checks=[dict(CHECK, max_seam_gap=0.0)],
    )["job_id"]
    broken = _attempt(2, OPTIONS[1])
    broken[1][0] += 1 / 8
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0), _attempt(2, OPTIONS[0], error=1 / 32), broken
    )
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert failed["completed"] == 1 and failed["can_resume"]
    assert job_worker.execute_java.call_count == 3
    assert not (tmp_path / "segmented.mph").exists()
    assert not any(jobs.directory(jid).glob("attempt-1-stage-2-trial-*.mph"))


@pytest.mark.parametrize("damage", ["model", "log", "series"])
def test_waiting_winner_must_be_rechecked_before_commit(submit, control, tmp_path, damage):
    jid = _restart(submit, control, bdf_restart_candidates=[*OPTIONS[:2], POLICY])["job_id"]
    directory = jobs.directory(jid)
    simulate = _simulate(
        _attempt(0), _attempt(2, OPTIONS[0], error=1 / 64), _attempt(2, OPTIONS[1], error=1 / 32)
    )

    def damage_previous(code, **kw):
        result = simulate(code, **kw)
        if job_worker.execute_java.call_count == 3:
            pending = jobs.read(directory)["pending_restart_trials"]
            assert len(pending) == 1 and pending[0]["passed"]
            path = directory / "attempt-1-stage-2-trial-1.mph"
            if damage == "model":
                path.write_bytes(b"changed checkpoint")
            else:
                log = path.with_suffix(".log")
                if damage == "log":
                    log.unlink()
                else:
                    # Keep the original solver controls but swap the measured series.
                    other = kw["output_model"].with_suffix(".log")
                    prefix = log.read_bytes().partition(b"HYDRO_METRIC=")[0]
                    log.write_bytes(
                        prefix
                        + b"HYDRO_METRIC="
                        + other.read_bytes().partition(b"HYDRO_METRIC=")[2]
                    )
        return result

    job_worker.execute_java.side_effect = damage_previous
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "MODEL_VALIDATION_FAILED" and failed["completed"] == 1
    assert not (tmp_path / "segmented.mph").exists()
    assert not any(directory.glob("attempt-1-stage-2-trial-*.mph"))


def _bounded(start, choice, error):
    return _segment(start, error=error), f"{MARKER}{choice[KEY]}\n"


def test_bounded_worker_reuses_only_the_winning_checkpoint_on_failure_and_resume(queue, tmp_path):
    first, second, replacement = OPTIONS
    jid = queue(bdf_restart_candidates=[first, second, POLICY])["job_id"]
    directory = jobs.directory(jid)
    solver = job_worker.execute_java
    solver.side_effect = _distinct_models(
        _adaptive_solver(
            (_segment(0), ""),
            _bounded(6, first, 1 / 64),
            _bounded(6, second, 1 / 32),
            _bounded(12, first, 1 / 8),
            _bounded(12, second, -1 / 8),
        )
    )
    job_worker.main(jid, 1)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert not (tmp_path / "segmented.mph").exists()
    _, winner = failed["checkpoints"]
    assert winner["accepted_trial"] == 1 and winner["max_step_s"] == H
    assert [t["passed"] for t in winner["restart_trials"]] == [True, True]
    assert [t["passed"] for t in failed["failed_restart_trials"]] == [False, False]
    assert solver.call_count == 5
    for call, trial in zip(solver.call_args_list[3:], failed["failed_restart_trials"], strict=True):
        assert call.kwargs["source_model"] == Path(winner["path"])
        assert trial["input_sha256"] == winner["sha256"]
    page = jobs.read_checkpoint_series(jid, 2, DROP["name"], offset=1, limit=1)
    assert page["accepted_trial"] == 1 and page["rows"][0]["signed_error"] == 1 / 64
    assert (
        jobs.resume_job(jid, preflight_only=True)["next_restart"]["restart_minimization"] == POLICY
    )
    options = dict(bdf_restart_candidates=[replacement])
    preview = jobs.resume_job(jid, preflight_only=True, **options)
    assert preview["recovery"]["input_sha256"] == winner["sha256"]
    assert "restart_minimization" not in preview["next_restart"]
    assert jobs.read(directory) == failed
    assert jobs.resume_job(jid, **options)["attempt"] == 2
    solver.side_effect = _adaptive_solver(_bounded(12, replacement, 0.0))
    job_worker.main(jid, 2)
    done = jobs.read(directory)
    assert done["state"] == "succeeded", done.get("error")
    assert done["checkpoints"][:2] == failed["checkpoints"]
    assert solver.call_args.kwargs["source_model"] == Path(winner["path"])
    assert done["checkpoints"][-1]["restart_trials"][0]["input_sha256"] == winner["sha256"]
    assert jobs.compute_file_hash(tmp_path / "segmented.mph") == done["output_sha256"]
    jobs.verify_accepted_results(done)
