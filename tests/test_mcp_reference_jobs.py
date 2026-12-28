"""Exercise reference-based restart acceptance with a real job store and no JVM."""

import base64
import struct
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import job_worker, jobs, model_guard

TIMES = [0.0, 0.5, 1.25, 1.75, 2.5]
PRESSURE = [0.0, 1.0, 1.25, 1.5, 1.625]
DROP = dict(
    name="pressure_drop",
    method="AvSurface",
    component="duct",
    expression="p",
    selection="inlet",
    reference_selection="outlet",
    unit="Pa",
)
CHECK = dict(DROP, max_abs_error=0.25, max_first_new_error=0.0625)


def _check_recovery(failed, scope):
    recovery = failed["recovery"]
    assert recovery["action"] == "review_result_quality"
    assert recovery["reference_failure_scope"] == scope
    assert recovery["reference_guidance"]


def _trace(times, *rows):
    count = len(times)
    log = f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
    log += "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n"
    log += f"HYDRO_CHECKPOINT_TIMES={count} {times[0]} {times[-1]}\n"
    for index, values in enumerate(rows):
        payload = base64.b64encode(struct.pack(f">{count}d", *values)).decode("ascii")
        log += f"HYDRO_METRIC={index} 0 {count} {payload}\n"
    return log


def _solver(*stages):
    pending = iter(stages)

    def solve(code, source_model, output_model, **kwargs):
        assert "HYDRO_METRIC=" in code
        log = _trace(*next(pending))
        output_model.with_suffix(".log").write_bytes(log.encode("ascii"))
        output_model.write_bytes(source_model.read_bytes() + b"stage")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=log,
        )

    return solve


@pytest.fixture
def submit(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(model_guard, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    source = tmp_path / "duct.mph"
    source.write_bytes(b"test model")

    def queue(**changes):
        options = dict(
            source_model=str(source),
            output_model=str(tmp_path / "segmented.mph"),
            solver_tag="sol1",
            time_points_s=TIMES,
            checkpoint_every=2,
            bdf_steps_per_interval=4,
            quality_checks=[CHECK],
        )
        return jobs.submit_solve(**{**options, **changes})

    return queue


@pytest.fixture
def continuous(submit, tmp_path):
    ticket = submit(
        output_model=str(tmp_path / "continuous.mph"),
        checkpoint_every=len(TIMES) - 1,
        quality_checks=[DROP],
    )
    assert ticket["state"] == "queued"
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES, PRESSURE))
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded" and status["completed"] == 1
    assert (jobs.directory(jid) / "attempt-1-stage-1.log").is_file()
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected worker invocation")
    return jid


@pytest.mark.parametrize("ready", [False, True])
def test_auto_binds_the_resolved_backend_to_cpu_reference(submit, continuous, monkeypatch, ready):
    probe = Mock(return_value={"ready": ready})
    monkeypatch.setattr(jobs.preflight.gpu, "inspect", probe)
    result = submit(reference_job_id=continuous, solver_backend="auto", preflight_only=True)
    probe.assert_called_once_with()
    if ready:
        assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    else:
        assert result["preflight"]["ready"]
        assert result["preflight"]["solver_backend_selected"] == "cpu"
        assert result["reference"]["job_id"] == continuous
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_initial_pressure_error_precedes_any_restart(submit, continuous, tmp_path):
    jid = submit(reference_job_id=continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES[:3], [0.0, 0.5, 1.25]))
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED" and failed["completed"] == 0
    ref = failed["failed_quality"]["checks"][0]["reference"]
    assert ref["first_new_time_s"] is None and ref["max_abs_error_time_s"] == TIMES[1]
    assert [f["reason"] for f in ref["failures"]] == ["max_abs_error"]
    _check_recovery(failed, "initial_segment")
    assert failed["recovery"]["next_stage"] == 1
    assert failed["recovery"]["input_sha256"] == jobs.compute_file_hash(tmp_path / "duct.mph")


def test_absolute_bound_failure_with_matching_reference_has_no_reference_guidance(
    submit, continuous
):
    jid = submit(reference_job_id=continuous, quality_checks=[dict(CHECK, max=1.0)])["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES[:3], PRESSURE[:3]))
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    metric = failed["failed_quality"]["checks"][0]
    assert metric["reference"]["passed"]
    assert [f["reason"] for f in metric["failures"]] == ["above_max"]
    assert failed["recovery"]["action"] == "review_result_quality"
    assert "reference_failure_scope" not in failed["recovery"]
    assert "reference_guidance" not in failed["recovery"]


def test_first_new_pressure_error_blocks_publication_until_refined_resume(
    submit, continuous, tmp_path
):
    preview = submit(reference_job_id=continuous, preflight_only=True)
    assert preview["preflight"]["ready"]
    jobs.subprocess.Popen.assert_not_called()
    jid = submit(reference_job_id=continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], PRESSURE[:3]),
        (TIMES[2:], [1.25, 1.375, 1.625]),
        (TIMES[2:], [1.25, 1.4375, 1.625]),
    )
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert failed["completed"] == 1 and not (tmp_path / "segmented.mph").exists()
    accepted = failed["latest_checkpoint"]
    first = accepted["quality"]["checks"][0]["reference"]
    assert first["passed"] and first["first_new_time_s"] is None
    metric = failed["failed_quality"]["checks"][0]
    assert not metric["passed"] and metric["seam_gap"] == 0
    ref = metric["reference"]
    assert not ref["passed"] and ref["first_new_time_s"] == TIMES[3]
    assert ref["first_new_signed_error"] == -0.125
    assert [f["reason"] for f in ref["failures"]] == ["max_first_new_error"]
    _check_recovery(failed, "restarted_segment")
    assert failed["recovery"]["next_stage"] == 2
    assert failed["recovery"]["input_sha256"] == accepted["sha256"]

    preview = jobs.resume_job(jid, preflight_only=True, bdf_restart_refinement=4)
    assert preview["preflight"]["ready"] and preview["recovery"]["next_stage"] == 2
    ticket = jobs.resume_job(jid, bdf_restart_refinement=4)
    assert ticket["previous_attempt"]["failed_quality"] == failed["failed_quality"]
    job_worker.main(jid, 2)
    completed = jobs.get_job_status(jid)
    assert completed["state"] == "succeeded" and completed["completed"] == 2
    prior, latest = jobs.list_checkpoints(jid)["checkpoints"]
    assert prior == accepted and latest["attempt"] == 2
    assert latest["bdf_restart_refinement"] == 4
    ref = latest["quality"]["checks"][0]["reference"]
    assert ref["passed"] and ref["first_new_signed_error"] == -0.0625
    assert ref["max_abs_error_frame"] == 2 and ref["max_abs_error_time_s"] == TIMES[3]
    assert jobs.compute_file_hash(tmp_path / "segmented.mph") == latest["sha256"]
    assert job_worker.execute_java.call_count == 3


def test_late_peak_fails_even_when_first_new_frame_matches(submit, continuous):
    jid = submit(reference_job_id=continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], PRESSURE[:3]), (TIMES[2:], [1.25, 1.5, 1.25])
    )
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    ref = failed["failed_quality"]["checks"][0]["reference"]
    assert ref["first_new_signed_error"] == 0
    assert ref["max_abs_error_frame"] == 3 and ref["max_abs_error_time_s"] == TIMES[-1]
    assert [f["reason"] for f in ref["failures"]] == ["max_abs_error"]
    _check_recovery(failed, "restarted_segment")


def test_only_metrics_with_error_limits_use_reference_by_definition(submit, continuous):
    time = dict(name="time", expression="t", unit="s", min=0, max=3)
    exact = dict(DROP, max_abs_error=0)
    jid = submit(reference_job_id=continuous, quality_checks=[time, exact])["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], TIMES[:3], PRESSURE[:3]),
        (TIMES[2:], TIMES[2:], PRESSURE[2:]),
    )
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded"
    clock, pressure = status["latest_checkpoint"]["quality"]["checks"]
    assert "reference" not in clock and pressure["reference"]["max_abs_error"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"reference_job_id": None},
        {"quality_checks": None},
        {"quality_checks": [DROP]},
        {"quality_checks": [dict(DROP, max_first_new_error=0.1)]},
        {"quality_checks": [dict(CHECK, max_abs_error=-0.01)]},
        {"quality_checks": [dict(CHECK, max_first_new_error=-0.01)]},
        {"time_points_s": None, "bdf_steps_per_interval": None},
        {"checkpoint_every": len(TIMES)},
        {"transient_mode": "replay", "bdf_steps_per_interval": None},
        {"study_tags": ["init"]},
    ],
)
def test_reference_requires_paired_limits_and_real_restarts(submit, continuous, changes):
    options = {"reference_job_id": continuous, **changes}
    for preview in (True, False):
        result = submit(preflight_only=preview, **options)
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"solver_tag": "sol2"},
        {"bdf_steps_per_interval": 8},
        {"time_points_s": [0.0, 0.5, 1.125, 1.75, 2.5]},
        {"quality_checks": [dict(CHECK, expression="2*p")]},
        {"quality_checks": [dict(CHECK, unit="kPa")]},
        {"quality_checks": [dict(CHECK, method="AvLine")]},
        {"quality_checks": [dict(CHECK, component="other")]},
        {"quality_checks": [dict(CHECK, selection="wall")]},
        {"quality_checks": [dict(CHECK, reference_selection="wall")]},
    ],
)
def test_incompatible_reference_fails_before_solver_launch(submit, continuous, changes):
    for preview in (True, False):
        response = submit(reference_job_id=continuous, preflight_only=preview, **changes)
        assert response["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("running", [False, True])
def test_pending_or_segmented_result_cannot_serve_as_continuous_reference(
    submit, tmp_path, running
):
    ticket = submit(
        output_model=str(tmp_path / "other.mph"),
        checkpoint_every=len(TIMES) if running else 2,
        quality_checks=[DROP],
    )
    jid = ticket["job_id"]
    if not running:
        job_worker.execute_java.side_effect = _solver(
            (TIMES[:3], PRESSURE[:3]), (TIMES[2:], PRESSURE[2:])
        )
        job_worker.main(jid, 1)
        assert jobs.get_job_status(jid)["state"] == "succeeded"
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    result = submit(reference_job_id=jid)
    assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("damage", ["source", "reference_trace"])
def test_reference_identity_and_interior_samples_are_pinned(submit, continuous, tmp_path, damage):
    if damage == "source":
        (tmp_path / "duct.mph").write_bytes(b"different model")
    else:
        # Keep endpoints, count, time grid and log syntax valid. Change just one interior value.
        log = jobs.directory(continuous) / "attempt-1-stage-1.log"
        log.write_bytes(_trace(TIMES, [0, 1, 1.25, 1.49, 1.625]).encode("ascii"))
    for preview in (True, False):
        response = submit(reference_job_id=continuous, preflight_only=preview)
        assert response["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_reference_is_rechecked_after_queueing_and_before_retry(submit, continuous):
    jid = submit(reference_job_id=continuous)["job_id"]
    trace = jobs.directory(continuous) / "attempt-1-stage-1.log"
    trace.write_bytes(_trace(TIMES, [0, 1, 1.25, 1.49, 1.625]).encode("ascii"))
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert failed["completed"] == 0
    for preview in (True, False):
        response = jobs.resume_job(jid, preflight_only=preview)
        assert response["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.get_job_status(jid)["attempt"] == 1
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("damage", ["pin", "measurement", "limit"])
def test_accepted_reference_evidence_must_survive_recovery(submit, continuous, damage):
    jid = submit(reference_job_id=continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], PRESSURE[:3]),
        (TIMES[2:], [1.25, 1.375, 1.625]),
    )
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    j = jobs.read(d)
    assert j["state"] == "failed" and len(j["checkpoints"]) == 1
    if damage == "pin":
        del j["reference"]
    elif damage == "measurement":
        del j["checkpoints"][0]["quality"]["checks"][0]["reference"]["max_abs_error"]
    else:
        j["quality_checks"][0]["max_abs_error"] = 1234.0
    jobs.write(d, j)
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.get_job_status(jid)["attempt"] == 1
