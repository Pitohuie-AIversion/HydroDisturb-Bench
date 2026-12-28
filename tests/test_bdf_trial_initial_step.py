"""Offline BDF startup requests on a pinned continuous reference and two restarts."""

import math

import pytest
from test_adaptive_restart import FIRST, GRID, H, _segment
from test_adaptive_restart import queue as _queue
from test_mcp_reference_jobs import _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

submit = _submit
queue = _queue
BASE = (GRID[-1] - GRID[0]) / 1000
CAP = H / FIRST["refinement"]
KEY = "restart_initial_step_s"
AT_CAP = dict(FIRST, restart_initial_step_s=CAP)
HALF = dict(FIRST, restart_initial_step_s=CAP / 2)


@pytest.mark.parametrize(
    "bad",
    [
        None, False, True, "1e-6", 0, -CAP, math.inf, -math.inf, math.nan,
        math.nextafter(CAP, math.inf),
        math.ulp(GRID[6]),  # Advances from the first seam but rounds away at the second.
    ],
)
def test_invalid_initial_step_rejected_for_any_pending_seam_before_launch(queue, bad):
    for preview in (True, False):
        result = queue(
            bdf_restart_candidates=[FIRST, dict(FIRST, restart_initial_step_s=bad)],
            preflight_only=preview,
        )
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _assert_request(code, start, step):
    compact = "".join(code.split())
    assert f'set("clist",newString[]{{"{start}","{step}"}})' in compact
    assert f'set("initialstepbdf","{step}")' in compact
    assert f'getString("initialstepbdf"))!={step}' in compact


def test_distinct_first_step_trials_keep_reference_controls_and_log_actual_step(queue):
    options = dict(bdf_restart_candidates=[AT_CAP, HALF])
    preview = queue(**options, preflight_only=True)["next_restart"]
    assert preview["initial_step_s"] == BASE
    assert [c[KEY] for c in preview["candidates"]] == [CAP, CAP / 2]
    ticket = queue(**options)
    jid = ticket["job_id"]
    solve = job_worker.execute_java
    simulate = _solver(_segment(0), _segment(6, 2, 0.125), _segment(6), _segment(12))

    def with_log(code, **kwargs):
        result = simulate(code, **kwargs)
        if solve.call_count == 3:
            result["log"] = (
                "Step Time Stepsize Res Jac Sol Order Tfail NLfail LinErr LinRes\n"
                "1 0.01172 1.25e-6 1 1 1 1 0 0 0 0\n" + result["log"]
            )
            kwargs["output_model"].with_suffix(".log").write_bytes(result["log"].encode())
        return result

    solve.side_effect = with_log
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded"
    assert all(s["initial_step_s"] == BASE and KEY not in s for s in job["plan"])
    assert all(cp["initial_step_s"] == BASE for cp in job["checkpoints"])
    first, middle, last = job["checkpoints"]
    assert KEY not in first and middle[KEY] == CAP / 2 and last[KEY] == CAP
    rejected, accepted = middle["restart_trials"]
    assert rejected[KEY] == CAP and not rejected["passed"]
    assert accepted[KEY] == CAP / 2 and accepted["passed"]
    assert rejected["input_sha256"] == accepted["input_sha256"] == first["sha256"]
    assert accepted["first_accepted_step_s"] == 1.25e-6
    assert accepted["first_accepted_step_s"] == middle["bdf_restart_diagnostics"]["first_accepted_step_s"]
    for call, (index, step) in zip(
        solve.call_args_list, [(0, BASE), (6, CAP), (6, CAP / 2), (12, CAP)], strict=True
    ):
        _assert_request(call.args[0], GRID[index], step)
        if index:
            assert 'vars.getStringArray("clist")' in call.args[0]
            assert 'hdFirstStep.endsWith("[s]")' in call.args[0]


def test_failed_override_does_not_leak_into_default_candidate(queue):
    jid = queue(bdf_restart_candidates=[HALF, FIRST])["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _solver(_segment(0), _segment(6, 2, 0.125), _segment(6), _segment(12))
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    _, middle, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert middle["restart_trials"][0][KEY] == CAP / 2
    assert KEY not in middle["restart_trials"][1] and KEY not in middle
    _assert_request(solve.call_args_list[2].args[0], GRID[6], BASE)
    assert last[KEY] == CAP / 2


@pytest.mark.parametrize("damage", ["checkpoint", "trial", "plan", "rehashed", "request", None])
def test_resume_checks_selected_startup_and_replaces_only_pending_choices(queue, damage):
    jid = queue(bdf_restart_candidates=[AT_CAP])["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _solver(_segment(0), _segment(6), _segment(12, 2, 0.125))
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert failed["failed_restart_trials"][0][KEY] == CAP
    retained = failed["checkpoints"]
    assert len(retained) == 2 and retained[-1][KEY] == CAP
    options = dict(bdf_restart_candidates=[HALF])
    if damage:
        cp = retained[-1]
        if damage == "plan":
            failed["plan"][1]["restart_choices"][0][KEY] = CAP / 2
        elif damage == "request":
            cp["initial_step_s"] = CAP
        elif damage == "rehashed":
            cp[KEY] = cp["restart_trials"][0][KEY] = CAP / 2
            cp["acceptance_sha256"] = reference_run.acceptance_digest(failed, cp)
        else:
            target = cp if damage == "checkpoint" else cp["restart_trials"][0]
            target[KEY] = CAP / 2
        jobs.write(directory, failed)
        for preview in (True, False):
            result = jobs.resume_job(jid, **options, preflight_only=preview)
            assert result["error_code"] == "MODEL_VALIDATION_FAILED"
        assert jobs.subprocess.Popen.call_count == 1
        return

    preview = jobs.resume_job(jid, **options, preflight_only=True)
    assert preview["next_restart"]["candidates"][0][KEY] == CAP / 2
    assert preview["recovery"]["input_sha256"] == retained[-1]["sha256"]
    assert jobs.read(directory) == failed
    assert jobs.resume_job(jid, **options)["attempt"] == 2
    solve.side_effect = _solver(_segment(12))
    job_worker.main(jid, 2)
    resumed = jobs.read(directory)
    assert resumed["state"] == "succeeded" and resumed["reference"] == failed["reference"]
    assert resumed["checkpoints"][:2] == retained
    assert resumed["checkpoints"][-1][KEY] == CAP / 2
    _assert_request(solve.call_args_list[-1].args[0], GRID[12], CAP / 2)
