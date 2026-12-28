"""Offline reference checks on bounded adaptive replay, including early output frames."""

import pytest
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _check_recovery, _solver
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
continuous = _continuous


def _replay(submit, control, **options):
    return submit(transient_mode="replay", reference_job_id=control, **options)


@pytest.mark.parametrize("frames", [3, 4, 5])
def test_reference_covers_every_saved_frame_on_the_full_replay_grid(
    submit, continuous, tmp_path, frames
):
    preview = _replay(submit, continuous, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["reference"]["job_id"] == continuous
    jobs.subprocess.Popen.assert_not_called()
    jid = _replay(submit, continuous)["job_id"]
    first_values = PRESSURE[:frames]
    first_values[-1] += 0.125
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:frames], first_values), (TIMES, PRESSURE)
    )
    job_worker.main(jid, 1)
    done = jobs.get_job_status(jid)
    assert done["state"] == "succeeded" and done["completed"] == 2
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert first["saved_frames"] == frames and first["target_time_s"] == TIMES[2]
    assert first["time_s"] == TIMES[frames - 1] and last["saved_frames"] == len(TIMES)
    ref = first["quality"]["checks"][0]["reference"]
    assert ref["first_new_time_s"] is None and ref["first_new_signed_error"] is None
    assert ref["max_abs_error_frame"] == frames and ref["max_abs_error"] == 0.125
    assert ref["max_abs_error_time_s"] == TIMES[frames - 1]
    ref = last["quality"]["checks"][0]["reference"]
    assert ref["first_new_time_s"] == TIMES[3] and ref["max_abs_error"] == 0
    prefix, final = job_worker.execute_java.call_args_list
    assert "StopCondition" in prefix.args[0] and "StopCondition" not in final.args[0]
    for call in (prefix, final):
        assert call.kwargs["source_model"] == tmp_path / "duct.mph"
        code = call.args[0]
        assert "copySolution" not in code and 'set("tstepsbdf","manual")' not in code
        assert f'set("tlist","{" ".join(map(str, TIMES))}")' in code
        assert 'set("initialstepbdf","0.0025")' in code and 'set("maxstepbdf","0.125")' in code
    assert done["output_sha256"] == jobs.compute_file_hash(tmp_path / "segmented.mph")
    jobs.verify_accepted_results(jobs.read(jobs.directory(jid)))


def test_extra_frame_beyond_target_must_pass_the_full_prefix_limit(submit, continuous, tmp_path):
    jid = _replay(submit, continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES[:4], [*PRESSURE[:3], 2.0]))
    job_worker.main(jid, 1)
    fail = jobs.get_job_status(jid)
    assert fail["job_error_code"] == "RESULT_QUALITY_FAILED" and fail["completed"] == 0
    check = fail["failed_quality"]["checks"][0]["reference"]
    assert check["first_new_time_s"] is None and check["max_abs_error_frame"] == 4
    assert check["max_abs_error"] == 0.5 and check["max_abs_error_time_s"] == TIMES[3]
    assert [f["reason"] for f in check["failures"]] == ["max_abs_error"]
    _check_recovery(fail, "replay_prefix")
    assert not (tmp_path / "segmented.mph").exists()


def test_first_new_follows_planned_target_even_if_already_saved(submit, continuous, tmp_path):
    jid = _replay(submit, continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:4], PRESSURE[:4]),
        (TIMES, [*PRESSURE[:3], 1.375, PRESSURE[-1]]),
        (TIMES, [0.0, 0.875, 1.25, 1.4375, PRESSURE[-1]]),
    )
    job_worker.main(jid, 1)
    fail = jobs.get_job_status(jid)
    assert fail["job_error_code"] == "RESULT_QUALITY_FAILED" and fail["completed"] == 1
    ref = fail["failed_quality"]["checks"][0]["reference"]
    assert ref["first_new_signed_error"] == -0.125 and ref["first_new_time_s"] == TIMES[3]
    assert [f["reason"] for f in ref["failures"]] == ["max_first_new_error"]
    assert ref["failures"][0]["frame"] == 4
    _check_recovery(fail, "replay_prefix")
    assert fail["recovery"]["input_sha256"] == jobs.compute_file_hash(tmp_path / "duct.mph")
    assert not (tmp_path / "segmented.mph").exists()
    assert jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == fail["latest_checkpoint"] and last["attempt"] == 2
    ref = last["quality"]["checks"][0]["reference"]
    assert ref["first_new_signed_error"] == -0.0625 and ref["max_abs_error_frame"] == 2


@pytest.mark.parametrize(
    "grid",
    [TIMES[:2], [*TIMES, 3.0], [*TIMES[:3], 1.76], [0.01, *TIMES[1:3]]],
    ids=["short-of-target", "too-many-frames", "off-grid-extra-frame", "shifted-origin"],
)
def test_replay_rejects_invalid_saved_grid(submit, continuous, tmp_path, grid):
    jid = _replay(submit, continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver((grid, [*PRESSURE, 2.0][:len(grid)]))
    job_worker.main(jid, 1)
    fail = jobs.get_job_status(jid)
    assert fail["job_error_code"] == "MODEL_VALIDATION_FAILED" and fail["completed"] == 0
    assert not (tmp_path / "segmented.mph").exists()


def test_replay_matches_explicit_reference_first_step_and_rejects_other_controls(submit, tmp_path):
    baseline = submit(
        output_model=str(tmp_path / "continuous.mph"), checkpoint_every=len(TIMES),
        quality_checks=[DROP], bdf_initial_step_s=0.03125,
    )
    control = baseline["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES, PRESSURE))
    job_worker.main(control, 1)
    assert jobs.get_job_status(control)["state"] == "succeeded"
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    for change in ({}, {"bdf_initial_step_s": 0.015625}, {"bdf_steps_per_interval": 8}):
        for preview in (True, False):
            result = _replay(submit, control, preflight_only=preview, **change)
            assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    seam = _replay(
        submit, control, preflight_only=True, bdf_initial_step_s=0.03125,
        quality_checks=[dict(CHECK, max_seam_gap=0.01)],
    )
    assert seam["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
    jid = _replay(submit, control, bdf_initial_step_s=0.03125)["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES[:3], PRESSURE[:3]), (TIMES, PRESSURE))
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    for call in job_worker.execute_java.call_args_list:
        assert 'set("initialstepbdf","0.03125")' in call.args[0]
