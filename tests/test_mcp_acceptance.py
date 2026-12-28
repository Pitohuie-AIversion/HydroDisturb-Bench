"""Test local model inspection and result acceptance through the job APIs, with no COMSOL."""

import base64
import struct
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import (
    ComsolError,
    ModelValidationError,
    SolverFailedError,
)
from hydro_disturb_bench.mcp import job_worker, jobs, model_guard, quality_reader
from hydro_disturb_bench.mcp.quality import assess, validate_checks

GRID = [0.0, 0.1, 0.2]
CHECK = dict(
    name="压力",
    expression="p",
    method="AvSurface",
    unit="Pa",
    component="duct",
    selection="up",
    reference_selection="down",
    max=2,
    max_seam_gap=0.001,
)


@pytest.fixture
def submit(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(
        model_guard, "execute_java", Mock(side_effect=AssertionError("unexpected inspection"))
    )
    monkeypatch.setattr(
        job_worker, "execute_java", Mock(side_effect=AssertionError("unexpected JVM"))
    )
    source = tmp_path / "in.mph"
    source.write_bytes(b"baseline")

    def queue(**changes):
        opts = dict(
            source_model=str(source),
            output_model=str(tmp_path / "out.mph"),
            solver_tag="sol1",
            time_points_s=GRID,
            checkpoint_every=1,
        )
        return jobs.submit_solve(**{**opts, **changes})

    return queue


@pytest.mark.parametrize(
    "changes",
    [
        {"model_check": "automatic"},
        {"time_points_s": [False, 2.0]},
        {"time_points_s": [-1e308, 1e308]},
        {"time_points_s": ["0", "1"]},
        {"checkpoint_every": True},
        {"checkpoint_every": 0.5},
        {"solver_tag": ""},
        {"study_tags": "abc"},
        {"study_tags": [None]},
        {"timeout_sec": True},
        {"expected_source_sha256": 42},
        {"time_points_s": None, "stationary_batches": [True]},
        {"quality_checks": [CHECK], "transient_mode": "replay"},
        {"quality_checks": [CHECK], "checkpoint_every": 2},
        {"quality_checks": [dict(CHECK, selection='bad"tag')]},
    ],
)
def test_bad_plan_never_launches(submit, changes):
    for preview in (True, False):
        assert submit(preflight_only=preview, **changes)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    model_guard.execute_java.assert_not_called()


def inspect_log(faults=0):
    return (
        f"HYDRO_MODEL=1 1 1 1 1 3 {faults} 1\n"
        + ("HYDRO_FAULT=overlapping_boundaries/c/spf/inlet/wall/2\n" if faults else "")
        + "HYDRO_NOTE=no_component_material/c\nHYDRO_MODEL_END\n"
    )


def fake_probe(text):
    def probe(code, source_model, **opts):
        assert ".run(" not in code and ".runAll(" not in code
        assert "output_model" not in opts
        assert '"sol1"' in code
        return dict(source_sha256=jobs.compute_file_hash(source_model), log=text)

    return probe


def test_model_inspection_blocks_faults_without_starting_worker(submit):
    model_guard.execute_java.side_effect = fake_probe(inspect_log(1))
    opts = dict(model_check="physics", quality_checks=[CHECK])
    preview = submit(preflight_only=True, **opts)
    assert preview["status"] == "SUCCESS" and not preview["preflight"]["ready"]
    assert preview["preflight"]["model"]["counts"]["boundary_selections"] == 3
    assert preview["preflight"]["blockers"][0].startswith("overlapping_boundaries/")
    assert submit(**opts)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.list_jobs()["total"] == 0
    jobs.subprocess.Popen.assert_not_called()


def test_model_probe_follows_resource_admission_and_hash_checks(submit):
    assert not submit(model_check="physics", min_available_memory_bytes=2**62, preflight_only=True)[
        "preflight"
    ]["ready"]
    assert (
        submit(model_check="structure", expected_source_sha256="0" * 64)["error_code"]
        == "MODEL_VALIDATION_FAILED"
    )
    model_guard.execute_java.assert_not_called()
    model_guard.execute_java.side_effect = fake_probe(inspect_log())
    result = submit(model_check="physics", preflight_only=True)
    assert result["preflight"]["ready"] and result["preflight"]["warnings"]
    assert result["preflight"]["model"]["source_sha256"] == result["source_sha256"]
    assert submit(preflight_only=True)["preflight"].get("model") is None
    assert model_guard.execute_java.call_count == 1


@pytest.mark.parametrize(
    "text",
    [
        "",
        inspect_log() * 2,
        inspect_log().replace("HYDRO_MODEL_END", ""),
        inspect_log(1).replace("HYDRO_FAULT", "unknown"),
    ],
)
def test_unverified_probe_cannot_authorize_a_solve(submit, text):
    model_guard.execute_java.side_effect = fake_probe(text)
    assert submit(model_check="physics")["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()


def metric(values, offset=0, size=None):
    packed = struct.pack(f">{len(values)}d", *values)
    encoded = base64.b64encode(packed).decode()
    return f"HYDRO_METRIC=0 {offset} {size or len(values)} {encoded}\n"


def test_long_metric_is_read_from_private_log_not_truncated_tail(tmp_path):
    path = tmp_path / "progress"
    path.write_text(metric([1.0] * 256, size=257) + metric([2.0], 256, 257) + "." * 300000)
    report = quality_reader.check_result(validate_checks([CHECK]), path, "tail", 257, None)
    assert report["passed"] and report["checks"][0]["last"] == 2


def test_metric_stream_does_not_displace_time_readback(tmp_path):
    path = tmp_path / "progress"
    marker = "HYDRO_CHECKPOINT_TIMES=25600 0 25599"
    chunks = "".join(metric([1.0] * 256, i * 256, 25600) for i in range(100))
    path.write_bytes(f"{marker}\r\n{chunks}DONE\r\n".encode())
    assert marker not in jobs.tail(path, 256 * 1024)
    log = job_worker._solver_tail(path)
    assert log.splitlines() == [marker, "DONE"]
    assert quality_reader.check_result(validate_checks([CHECK]), path, log, 25600, None)["passed"]


@pytest.mark.parametrize(
    "text", ["", metric([1]), metric([1, 2]) * 2, "HYDRO_METRIC=0 0 2 !!!\n", metric([1, 2], 1, 3)]
)
def test_invalid_quality_readback_fails_closed(tmp_path, text):
    with pytest.raises(ComsolError, match="RESULT_QUALITY_FAILED"):
        quality_reader.check_result(validate_checks([CHECK]), tmp_path / "missing", text, 2, None)


def test_quality_failure_does_not_commit_bad_stage_or_publish(submit, tmp_path):
    rows = iter([(0, 0.1, [0.0, 1.0]), (0.1, 0.2, [1.1, 3.0]), (0.1, 0.2, [1.0, 1.5])])

    def solve(code, source_model, output_model, **kwargs):
        assert code.index("sol.runAll();") < code.index("HYDRO_METRIC=")
        assert 'ds.set("solution",hdSolver)' in code
        assert "dataset().remove(hdData)" in code
        a, b, values = next(rows)
        output_model.write_bytes(b"stage")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
            f"HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_CHECKPOINT_TIMES=2 {a} {b}\n"
            + metric(values),
        )

    job_worker.execute_java.side_effect = solve
    jid = submit(quality_checks=[CHECK])["job_id"]
    job_worker.main(jid, 1)
    st = jobs.get_job_status(jid)
    assert st["completed"] == 1 and st["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert st["recovery"]["action"] == "review_result_quality"
    assert st["failed_quality"]["checks"][0]["seam_gap"] == pytest.approx(0.1)
    assert st["latest_checkpoint"]["quality"]["passed"]
    assert not (tmp_path / "out.mph").exists()
    assert jobs.resume_job(jid, preflight_only=True)["recovery"]["next_stage"] == 2
    assert jobs.resume_job(jid)["previous_attempt"]["failed_quality"] == st["failed_quality"]
    job_worker.main(jid, 2)
    saved = jobs.list_checkpoints(jid)["checkpoints"]
    assert saved[0] == st["latest_checkpoint"] and saved[1]["quality"]["passed"]
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    assert job_worker.execute_java.call_count == 3


def test_legacy_seam_is_recomputed_only_for_time_restarts():
    checks = validate_checks([CHECK])
    first = assess(checks, [[0, 1]])
    second = assess(checks, [[1.0001, 1.5]], first)
    job = dict(
        plan=[dict(solver="sol1", times=[0, 1]), dict(solver="sol1", times=[1, 2], seed=True)],
        quality_checks=checks, checkpoints=[dict(quality=first), dict(quality=second)],
    )
    jobs.verify_accepted_results(job)
    item = second["checks"][0]
    original_gap = item["seam_gap"]
    item["seam_gap"] = 0.0
    with pytest.raises(ModelValidationError, match="quality evidence"):
        jobs.verify_accepted_results(job)
    item["seam_gap"] = original_gap
    checks[0]["max_seam_gap"] = 1e-6
    with pytest.raises(ModelValidationError, match="quality evidence"):
        jobs.verify_accepted_results(job)

    # Each stationary batch evaluates one scalar per metric without a shared time.
    del checks[0]["max_seam_gap"]
    job["plan"] = [dict(solver="sol1", iterations=6, seed=seed) for seed in (False, True)]
    job["checkpoints"] = [dict(quality=assess(checks, [[x]])) for x in (0, 1)]
    jobs.verify_accepted_results(job)


@pytest.mark.parametrize("damage", [
    "missing", "unit", "passed", "last", "name", "frames",
    "max_changed", "min_changed", "threshold", "expression", "drop_digest", "drop_checks",
    "legacy_max", "legacy_threshold", "legacy_gap", "legacy_step", "legacy_first_step",
])
def test_corrupt_acceptance_evidence_stops_before_retry(submit, damage):
    def solve(code, source_model, output_model, **kwargs):
        if "hdseed" in code:
            raise SolverFailedError("failed at second stage")
        output_model.write_bytes(b"stage")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
            "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_CHECKPOINT_TIMES=2 0 0.1\n"
            + metric([0, 1]),
        )

    job_worker.execute_java.side_effect = solve
    jid = submit(quality_checks=[CHECK])["job_id"]
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    j = jobs.read(d)
    assert j["state"] == "failed" and len(j["checkpoints"]) == 1
    cp = j["checkpoints"][0]
    assert len(j["quality_checks_sha256"]) == len(cp["quality_sha256"]) == 64
    item = cp["quality"]["checks"][0]
    if damage.startswith("legacy_"):
        del cp["quality_sha256"], j["quality_checks_sha256"]
        jobs.verify_accepted_results(j)
    if damage == "missing":
        del cp["quality"]
    elif damage in ("max_changed", "legacy_max"):
        item["max"] = 99.0
    elif damage == "min_changed":
        item["min"] = -0.1
    elif damage in ("threshold", "legacy_threshold"):
        j["quality_checks"][0]["max"] = 0.02
    elif damage == "expression":
        j["quality_checks"][0]["expression"] = "2*p"
    elif damage == "drop_checks":
        del j["quality_checks"]
    elif damage == "drop_digest":
        del cp["quality_sha256"]
    elif damage == "legacy_gap":
        item["seam_gap"] = 0.001
    elif damage == "legacy_step":
        item["max_abs_step"] = 0
    elif damage == "legacy_first_step":
        item["first_abs_step"] = 0
    else:
        item[damage] = None
    jobs.write(d, j)
    for preview in (True, False):
        assert (
            jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
        )
    jobs.write(d, j, state="queued", attempt=2)
    job_worker.execute_java.reset_mock()
    job_worker.main(jid, 2)
    assert jobs.read(d)["job_error_code"] == "MODEL_VALIDATION_FAILED"
    job_worker.execute_java.assert_not_called()


def test_recognized_failure_routes_to_specific_recovery(submit):
    job_worker.execute_java.side_effect = SolverFailedError(
        "重复误差测试失败，可能已达到奇点。\n时间：0.015625 s。"
    )
    jid = submit()["job_id"]
    job_worker.main(jid, 1)
    st = jobs.get_job_status(jid)
    assert st["recovery"]["action"] == "review_time_steps"
    assert st["job_diagnosis"]["time_s"] == 0.015625
    assert st["job_diagnosis"]["suggestions"]


@pytest.mark.parametrize("method,dim", [("AvSurface", 2), ("IntLine", 1), ("IntVolume", 3)])
def test_metric_selection_scope_checked_even_without_model_probe(method, dim):
    checks = validate_checks([dict(CHECK, method=method)])
    probe = model_guard.snippet([{"solver": "sol1"}], "structure", checks)
    assert "wrong_metric_dimension/" in probe
    for tag in ("up", "down"):
        assert f'{{"duct","{tag}","{dim}"}}' in probe
    evaluate = quality_reader.evaluation_code(checks)
    assert 'ds.getString("comp")' in evaluate and 'ds.getString("geom")' in evaluate
    assert "selected.dimension()" in evaluate
    assert "a.selection().named(tag)" in evaluate and "a.selection().set(" not in evaluate
