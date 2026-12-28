"""Exercise explicit, bounded search extensions with a simulated solver and real job store."""

from pathlib import Path

import pytest
from test_adaptive_restart import H, _segment
from test_adaptive_restart import queue as _queue
from test_mcp_continue_search import _interrupt
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, MARKER, _attempt, _restart, _simulate
from test_mcp_reference_jobs import _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import BISECT, HIGH, LOW, MINIMIZE, NAME, POLICY
from test_mcp_restart_variables import _simulate as _adaptive_solver

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
queue = _queue


def _reject(jid, solve, attempt=1):
    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, attempt)
    failed = jobs.read(jobs.directory(jid))
    assert failed["state"] == "failed" and failed["job_error_code"] == "RESULT_QUALITY_FAILED", (
        failed.get("error")
    )
    assert len(failed["checkpoints"]) == 1 and not Path(failed["output_model"]).exists()
    assert all(t["passed"] is False for t in failed["failed_restart_trials"])
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected solve")
    return failed


@pytest.fixture
def exhausted(submit, control):
    # Deliberately descending. Selection uses the measured bracket, receipts retain run order.
    jid = _restart(submit, control, bdf_restart_candidates=[HIGH, LOW])["job_id"]
    return _reject(
        jid, _simulate(_attempt(0), _attempt(2, HIGH, error=3 / 8), _attempt(2, LOW, error=-1 / 8))
    )


def _invalid(failed, policy, *, code="INVALID_PARAMETER", **changes):
    jid = failed["job_id"]
    for preview in (True, False):
        result = jobs.resume_job(
            jid, preflight_only=preview, extend_restart_search=policy, **changes
        )
        assert result.get("error_code") == code, result
        assert jobs.read(jobs.directory(jid)) == failed
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _extend(failed, policy, seconds):
    jid = failed["job_id"]
    n = len(failed["failed_restart_trials"])
    extra = policy["max_trials"]
    options = dict(extend_restart_search=policy, timeout_sec=91)
    preview = jobs.resume_job(jid, preflight_only=True, **options)
    assert preview.get("preflight", {}).get("ready"), preview
    info = preview["next_restart"]
    assert info["next_candidate"] == {KEY: seconds}
    assert info["completed_trials"] == n and info["next_trial"] == n + 1
    assert info["remaining_trials"] == extra and info["max_trials"] == n + extra
    assert preview["timeout_sec"] == 91
    assert jobs.read(jobs.directory(jid)) == failed
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
    started = jobs.resume_job(jid, **options)
    assert started["next_restart"] == info
    assert started["attempt"] == failed["attempt"] + 1
    assert started["failed_restart_trials"] == failed["failed_restart_trials"]
    jobs.subprocess.Popen.assert_called_once()
    return preview


def test_recovery_suggests_only_bounded_extensions_of_an_exhausted_list(exhausted):
    jid = exhausted["job_id"]
    recovery = jobs.get_job_status(jid)["recovery"]
    assert recovery["restart_trials"] == {
        "continue_available": False,
        "next_trial": None,
        "remaining_trials": 0,
        "completed_trials": 2,
    }
    options = recovery["restart_search_extensions"]
    assert (
        len(options) == 2
        and dict(POLICY, max_trials=4) in options
        and dict(BISECT, max_trials=4) in options
    )
    for proposal in options:
        preview = jobs.resume_job(jid, extend_restart_search=proposal, preflight_only=True)
        assert preview["next_restart"]["max_trials"] == 6
    assert jobs.read(jobs.directory(jid)) == exhausted
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    ("policy", "third", "fourth"), [(BISECT, 0.75, 0.625), (POLICY, 0.625, 0.53125)]
)
def test_extend_exhausted_list_uses_only_new_solves_and_preserves_order(
    exhausted, policy, third, fourth
):
    jid = exhausted["job_id"]
    preview = _extend(exhausted, policy, third)
    assert preview["expected_steps"] == 10 and preview["max_steps_with_retries"] == 20
    worker = job_worker.execute_java
    worker.side_effect = _simulate(
        _attempt(2, {KEY: third}, error=3 / 8), _attempt(2, {KEY: fourth}, error=-1 / 16)
    )
    job_worker.main(jid, 2)
    d = jobs.directory(jid)
    done = jobs.read(d)
    assert done["state"] == "succeeded", done.get("error")
    seed, cp = done["checkpoints"]
    assert seed == exhausted["checkpoints"][0]
    assert [call.kwargs["source_model"] for call in worker.call_args_list] == [
        Path(seed["path"])
    ] * 2
    assert [call.kwargs["output_model"].name for call in worker.call_args_list] == [
        "attempt-2-stage-2-trial-3.mph",
        "attempt-2-stage-2-trial-4.mph",
    ]
    assert cp["restart_trials"][:2] == exhausted["failed_restart_trials"]
    assert [t[KEY] for t in cp["restart_trials"]] == [1.0, 0.5, third, fourth]
    assert cp["restart_trial_resume"]["attempts"] == [1, 1]
    assert "restart_trial_resume" not in done
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page["accepted_trial"] == 4 and page["rows"][0]["signed_error"] == -1 / 16
    jobs.verify_accepted_results(done)
    jobs.verify_restart_logs(d, done)


def test_extend_same_interpolation_after_previous_extension_exhausts(exhausted):
    jid = exhausted["job_id"]
    policy = dict(POLICY, max_trials=1)
    _extend(exhausted, policy, 0.625)
    failed = _reject(jid, _simulate(_attempt(2, {KEY: 0.625}, error=3 / 8)), attempt=2)
    assert len(failed["failed_restart_trials"]) == 3
    assert jobs.get_job_status(jid)["recovery"]["restart_search_extensions"] == [
        dict(POLICY, max_trials=3)
    ]
    _invalid(failed, BISECT)
    _invalid(failed, dict(POLICY, interpolate_first_new_error="other"))
    _invalid(failed, dict(POLICY, max_trials=4))
    preview = _extend(failed, dict(POLICY, max_trials=3), 0.53125)
    assert preview["max_steps_with_retries"] == 30
    assert preview["next_restart"]["restart_interpolation"]["max_trials"] == 4
    job_worker.execute_java.side_effect = _simulate(_attempt(2, {KEY: 0.53125}))
    job_worker.main(jid, 3)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    job_worker.execute_java.assert_called_once()
    cp = done["checkpoints"][-1]
    assert cp["restart_trials"][:3] == failed["failed_restart_trials"]
    assert cp["restart_trial_resume"]["attempts"] == [1, 1, 2]
    assert Path(cp["path"]).name == "attempt-3-stage-2-trial-4.mph"


def test_extension_after_interrupt_and_continuation_retains_both_attempts(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, {KEY: 2.0}])["job_id"]
    stopped = _interrupt(
        jid,
        _simulate(_attempt(0), _attempt(2, LOW, error=-1 / 8), _attempt(2, HIGH, error=3 / 8)),
        2,
    )
    assert "restart_search_extensions" not in jobs.get_job_status(jid)["recovery"]
    _invalid(stopped, POLICY)
    assert jobs.resume_job(jid, continue_restart_trials=True)["attempt"] == 2
    failed = _reject(jid, _simulate(_attempt(2, {KEY: 2.0}, error=3 / 8)), attempt=2)
    _extend(failed, POLICY, 0.625)
    job_worker.execute_java.side_effect = _simulate(_attempt(2, {KEY: 0.625}))
    job_worker.main(jid, 3)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    assert done["checkpoints"][-1]["restart_trial_resume"]["attempts"] == [1, 1, 2]
    job_worker.execute_java.assert_called_once()


def test_extended_minimization_keeps_best_pass_and_its_original_ordinal(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH, MINIMIZE])["job_id"]
    failed = _reject(
        jid, _simulate(_attempt(0), _attempt(2, LOW, error=-1 / 8), _attempt(2, HIGH, error=3 / 8))
    )
    assert jobs.get_job_status(jid)["recovery"]["restart_search_extensions"] == [
        dict(MINIMIZE, max_trials=4)
    ]
    _invalid(failed, POLICY)
    preview = _extend(failed, dict(MINIMIZE, max_trials=2), 0.75)
    assert preview["max_steps_with_retries"] == 20
    job_worker.execute_java.side_effect = _simulate(
        _attempt(2, {KEY: 0.75}, error=1 / 32), _attempt(2, {KEY: 0.625}, error=1 / 16)
    )
    job_worker.main(jid, 2)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    assert job_worker.execute_java.call_count == 2
    cp = done["checkpoints"][-1]
    assert cp["restart_trials"][:2] == failed["failed_restart_trials"]
    assert [t["passed"] for t in cp["restart_trials"]] == [False, False, True, True]
    assert cp["accepted_trial"] == 3 and cp[KEY] == 0.75
    assert jobs.read_checkpoint_series(jid, 2, NAME)["accepted_trial"] == 3


def test_adaptive_extension_is_local_to_one_exhausted_restart(queue):
    jid = queue(bdf_restart_candidates=[LOW, HIGH])["job_id"]
    failed = _reject(
        jid,
        _adaptive_solver(
            (_segment(0), ""),
            (_segment(6, error=-1 / 8), f"{MARKER}0.5\n"),
            (_segment(6, error=3 / 8), f"{MARKER}1.0\n"),
        ),
    )
    preview = _extend(failed, BISECT, 0.75)
    assert preview["max_step_s"] == H and "max_steps_with_retries" not in preview
    job_worker.execute_java.side_effect = _adaptive_solver(
        (_segment(6), f"{MARKER}0.75\n"), (_segment(12), f"{MARKER}0.5\n")
    )
    job_worker.main(jid, 2)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    assert done["plan"][2] == failed["plan"][2]
    assert [jobs.read_checkpoint_series(jid, i, NAME)["accepted_trial"] for i in (2, 3)] == [3, 1]
    assert "restart_trial_resume" not in done["checkpoints"][-1]


@pytest.mark.parametrize(
    "policy",
    [
        {},
        {"max_trials": 1},
        {"interpolate_first_new_error": NAME},
        dict(BISECT, bisect_first_new_error="unknown"),
        dict(POLICY, extra=True),
        dict(POLICY, **BISECT),
        dict(MINIMIZE, max_trials=1),
        *[dict(POLICY, max_trials=value) for value in (True, False, 0, -1, 1.0, "2", None, 5)],
    ],
)
def test_invalid_extension_does_not_relaunch(exhausted, policy):
    _invalid(exhausted, policy)


@pytest.mark.parametrize(
    "changes",
    [
        dict(continue_restart_trials=True),
        dict(bdf_steps_per_interval=8),
        dict(bdf_restart_refinement=2),
        dict(bdf_restart_window_s=H),
        dict(remaining_stationary_batches=[2]),
        dict(bdf_restart_candidates=[HIGH, LOW]),
    ],
)
def test_extension_cannot_replace_controls_or_continue_an_unfinished_search(exhausted, changes):
    _invalid(exhausted, POLICY, **changes)


@pytest.mark.parametrize("policy", [BISECT, POLICY])
def test_extension_cannot_extrapolate_without_a_sign_change(submit, control, policy):
    jid = _restart(submit, control, bdf_restart_candidates=[LOW, HIGH])["job_id"]
    failed = _reject(
        jid, _simulate(_attempt(0), _attempt(2, LOW, error=1 / 8), _attempt(2, HIGH, error=3 / 8))
    )
    assert "restart_search_extensions" not in jobs.get_job_status(jid)["recovery"]
    _invalid(failed, policy)


def test_step_refinements_cannot_be_reused_as_variables_samples(queue):
    jid = queue()["job_id"]
    failed = _reject(jid, _solver(_segment(0), _segment(6, error=1 / 8), _segment(6, error=-3 / 8)))
    assert "restart_search_extensions" not in jobs.get_job_status(jid)["recovery"]
    _invalid(failed, POLICY)


def test_six_distinct_rejections_exhaust_the_stage_even_with_a_sign_change(submit, control):
    candidates = [{KEY: float(i)} for i in range(1, 7)]
    jid = _restart(submit, control, bdf_restart_candidates=candidates)["job_id"]
    failed = _reject(
        jid,
        _simulate(
            _attempt(0),
            *(_attempt(2, c, error=(-1) ** i / 8) for i, c in enumerate(candidates)),
        ),
    )
    assert len(failed["failed_restart_trials"]) == 6
    assert "restart_search_extensions" not in jobs.get_job_status(jid)["recovery"]
    _invalid(failed, dict(BISECT, max_trials=1))


@pytest.mark.parametrize("when", ["before_preview", "after_queue"])
def test_extension_revalidates_each_rejection_before_starting_the_solver(exhausted, when):
    jid = exhausted["job_id"]
    path = jobs.directory(jid) / "attempt-1-stage-2-trial-1.log"
    if when == "after_queue":
        _extend(exhausted, POLICY, 0.625)
        with path.open("ab") as stream:
            stream.write(b"Changed after queueing\n")
        job_worker.main(jid, 2)
        failed = jobs.get_job_status(jid)
        assert failed["job_error_code"] == "MODEL_VALIDATION_FAILED" and failed["completed"] == 1
        job_worker.execute_java.assert_not_called()
    else:
        path.unlink()
        _invalid(exhausted, POLICY, code="MODEL_VALIDATION_FAILED")
