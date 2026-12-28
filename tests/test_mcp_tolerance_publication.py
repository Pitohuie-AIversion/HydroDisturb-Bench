"""Require durable tolerance evidence through publication, without solver_cores."""

import pytest
from test_mcp_bdf_tolerance import FIRST, FULL, RTOL, SECOND, _with_readback
from test_mcp_bdf_tolerance import MARKER as RTOL_MARKER
from test_mcp_reference_jobs import DROP, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_segregated_tolerance import FACTOR, KEY, MARKER

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit


@pytest.fixture(params=["rtol", "ntolfact"])
def tolerance(request):
    if request.param == "rtol":
        return {"bdf_relative_tolerance": RTOL}, RTOL_MARKER
    return {KEY: FACTOR}, MARKER


def test_bridge_tail_cannot_replace_missing_tolerance_log(submit, tmp_path, tolerance):
    options, marker = tolerance
    jid = submit(quality_checks=[DROP], **options)["job_id"]
    solve = _solver(FIRST, SECOND)

    def tail_only(code, **kwargs):
        result = solve(code, **kwargs)
        kwargs["output_model"].with_suffix(".log").unlink()
        result["log"] = marker + result["log"]
        return result

    job_worker.execute_java.side_effect = tail_only
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert failed["completed"] == 0 and not (tmp_path / "segmented.mph").exists()
    job_worker.execute_java.assert_called_once()


@pytest.mark.parametrize("damage", ["remove", "change", "reference"])
def test_publish_and_recover_recheck_earlier_tolerance_log(submit, tmp_path, tolerance, damage):
    options, marker = tolerance
    if damage == "reference":
        ref = submit(
            output_model=str(tmp_path / "continuous.mph"),
            checkpoint_every=len(TIMES) - 1,
            quality_checks=[DROP],
            **options,
        )["job_id"]
        job_worker.execute_java.side_effect = _with_readback(_solver(FULL), marker)
        job_worker.main(ref, 1)
        assert jobs.get_job_status(ref)["state"] == "succeeded"
        job_worker.execute_java.reset_mock()
        jid = submit(reference_job_id=ref, **options)["job_id"]
        owner = ref
    else:
        jid = submit(quality_checks=[DROP], **options)["job_id"]
        owner = jid
    path = jobs.directory(owner) / "attempt-1-stage-1.log"
    solve = _with_readback(_solver(FIRST, SECOND), marker, marker)
    original = None

    def damage_during_last_stage(code, **kwargs):
        nonlocal original
        result = solve(code, **kwargs)
        if kwargs["output_model"].stem == "attempt-1-stage-2":
            original = path.read_bytes()
            token = marker.encode("ascii")
            assert original.count(token) == 1
            replacement = b"" if damage == "remove" else token.partition(b"=")[0] + b"=0.5\n"
            path.write_bytes(original.replace(token, replacement))
        return result

    job_worker.execute_java.side_effect = damage_during_last_stage
    job_worker.main(jid, 1)
    stopped = jobs.get_job_status(jid)
    assert stopped["state"] == "failed" and stopped["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert stopped["completed"] == 2 and stopped["recovery"]["publish_only"]
    assert not (tmp_path / "segmented.mph").exists()
    jobs.subprocess.Popen.reset_mock()
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    assert jobs.get_job_status(jid)["attempt"] == 1

    path.write_bytes(original)
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    assert job_worker.execute_java.call_count == 2
