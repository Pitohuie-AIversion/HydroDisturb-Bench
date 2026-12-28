"""Offline fixed BDF replay through the local job store, with a simulated solver."""

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_reference_jobs import CHECK, PRESSURE, TIMES, _check_recovery, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
DT = 0.125


def _prefix_solver(*prefixes):
    """The complete step table is in the job log, separate from the bridge tail."""
    simulate = _solver(*prefixes)
    grids = iter(times for times, _ in prefixes)

    def solve(code, **kw):
        times = next(grids)
        result = simulate(code, **kw)
        n = round((times[-1] - times[0]) / DT)
        progress = table(times[0], n, DT) + result["log"]
        kw["output_model"].with_suffix(".log").write_text(progress, encoding="ascii")
        return result

    return solve


@pytest.fixture
def control(submit, tmp_path):
    ticket = fixed(
        submit, output_model=str(tmp_path / "continuous.mph"), checkpoint_every=len(TIMES) - 1
    )
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver((TIMES, PRESSURE))
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected worker invocation")
    return jid


def replay(submit, control, **changes):
    options = dict(transient_mode="replay", reference_job_id=control, quality_checks=[CHECK])
    return fixed(submit, **{**options, **changes})


def test_fixed_replay_uses_exact_prefixes_and_rechecks_every_step(submit, control, tmp_path):
    preview = replay(submit, control, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["expected_steps"] == 10 + 20
    jobs.subprocess.Popen.assert_not_called()
    jid = replay(submit, control)["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver(
        (TIMES[:3], PRESSURE[:3]), (TIMES, PRESSURE)
    )
    job_worker.main(jid, 1)
    done = jobs.get_job_status(jid)
    assert done["state"] == "succeeded" and done["completed"] == 2
    checkpoints = jobs.list_checkpoints(jid)["checkpoints"]
    assert [c["logged_steps"] for c in checkpoints] == [10, 20]
    assert [c["saved_frames"] for c in checkpoints] == [3, 5]
    for cp, call, grid in zip(
        checkpoints, job_worker.execute_java.call_args_list, (TIMES[:3], TIMES), strict=True
    ):
        assert cp["fixed_step_verified"] and cp["bdf_fixed_step_s"] == DT
        assert cp["start_time_s"] == TIMES[0] and cp["time_s"] == grid[-1]
        assert call.kwargs["source_model"] == tmp_path / "duct.mph"
        code = call.args[0]
        assert "StopCondition" not in code and "copySolution" not in code
        assert 'set("tstepsbdf","manual")' in code and 'set("timestepbdf","0.125")' in code
        assert f'set("tlist","{" ".join(map(str, grid))}")' in code
    first, last = [c["quality"]["checks"][0]["reference"] for c in checkpoints]
    assert first["first_new_time_s"] is None
    assert last["first_new_time_s"] == TIMES[3] and last["max_abs_error"] == 0
    assert done["output_sha256"] == jobs.compute_file_hash(tmp_path / "segmented.mph")
    jobs.verify_accepted_results(jobs.read(jobs.directory(jid)))


def test_three_fixed_prefixes_from_nonzero_origin_without_reference(submit):
    grid = [4.0, 4.25, 4.5, 5.0, 5.25, 5.5]
    values = [*PRESSURE, 1.75]
    options = dict(time_points_s=grid, transient_mode="replay")
    assert fixed(submit, preflight_only=True, **options)["expected_steps"] == 4 + 10 + 12
    jid = fixed(submit, **options)["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver(
        *((grid[:n], values[:n]) for n in (3, 5, 6))
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    checkpoints = jobs.list_checkpoints(jid)["checkpoints"]
    assert [c["logged_steps"] for c in checkpoints] == [4, 10, 12]
    assert [c["saved_frames"] for c in checkpoints] == [3, 5, 6]
    assert all(c["start_time_s"] == grid[0] for c in checkpoints)
    jobs.verify_accepted_results(jobs.read(jobs.directory(jid)))


def test_replay_first_new_frame_is_after_the_previous_target_even_on_retry(
    submit, control, tmp_path
):
    jid = replay(submit, control)["job_id"]
    # Frame 4 fails only the first-new limit. On retry frame 2 differs by the
    # same amount, but this old frame is subject only to the whole-prefix limit.
    job_worker.execute_java.side_effect = _prefix_solver(
        (TIMES[:3], PRESSURE[:3]),
        (TIMES, [0.0, 1.0, 1.25, 1.375, 1.625]),
        (TIMES, [0.0, 0.875, 1.25, 1.4375, 1.625]),
    )
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED" and failed["completed"] == 1
    assert not (tmp_path / "segmented.mph").exists()
    ref = failed["failed_quality"]["checks"][0]["reference"]
    assert ref["first_new_signed_error"] == -0.125 and ref["first_new_time_s"] == TIMES[3]
    assert [f["reason"] for f in ref["failures"]] == ["max_first_new_error"]
    assert ref["failures"][0]["frame"] == 4
    _check_recovery(failed, "replay_prefix")
    assert failed["recovery"]["input_sha256"] == jobs.compute_file_hash(tmp_path / "duct.mph")
    assert jobs.resume_job(jid, preflight_only=True)["bdf_fixed_step_s"] == DT
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == failed["latest_checkpoint"] and last["attempt"] == 2
    ref = last["quality"]["checks"][0]["reference"]
    assert ref["first_new_signed_error"] == -0.0625 and ref["first_new_value"] == 1.4375
    assert ref["first_new_reference_value"] == PRESSURE[3] and ref["max_abs_error_frame"] == 2
    assert last["logged_steps"] == 20
    assert (tmp_path / "segmented.mph").read_bytes() == (
        tmp_path / "duct.mph"
    ).read_bytes() + b"stage"


def test_replay_limits_cover_the_recomputed_past(submit, control, tmp_path):
    jid = replay(submit, control)["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver(
        (TIMES[:3], PRESSURE[:3]), (TIMES, [0.0, 0.5, *PRESSURE[2:]])
    )
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED" and failed["completed"] == 1
    ref = failed["failed_quality"]["checks"][0]["reference"]
    assert ref["first_new_signed_error"] == 0 and ref["max_abs_error_time_s"] == TIMES[1]
    assert [f["reason"] for f in ref["failures"]] == ["max_abs_error"]
    _check_recovery(failed, "replay_prefix")
    assert not (tmp_path / "segmented.mph").exists()


def test_replay_rechecks_reference_steps_even_with_identical_metrics(submit, control):
    path = jobs.directory(control) / "attempt-1-stage-1.log"
    log = path.read_bytes()
    old = b"7 0.875 0.125 "
    assert log.count(old) == 1
    path.write_bytes(log.replace(old, b"7 0.875 0.0625 "))
    for preview in (True, False):
        response = replay(submit, control, preflight_only=preview)
        assert response["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_replay_rejects_mismatched_control_and_seam_limit(submit, control):
    for preview in (True, False):
        mismatch = replay(submit, control, bdf_fixed_step_s=DT / 2, preflight_only=preview)
        assert mismatch["error_code"] == "MODEL_VALIDATION_FAILED"
        checks = [dict(CHECK, max_seam_gap=0.01)]
        result = replay(submit, control, quality_checks=checks, preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
