"""Only synthetic inputs. All calls crossing the JVM boundary are mocked."""

import base64
from pathlib import Path
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs, license_probe, preflight, tools_workflow


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    src = tmp_path / "案例 🧪.mph"
    src.write_bytes(b"immutable")
    dest = tmp_path / "result.mph"
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(preflight, "_available_memory", lambda: 1234)
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No solver")))
    probe = Mock(side_effect=AssertionError("Unexpected licensing JVM"))
    monkeypatch.setattr(license_probe, "execute_java", probe)
    return (str(src), str(dest)), probe


@pytest.mark.parametrize(
    "mode, message, error",
    [
        ("entitlement", "covered", None),
        ("entitlement", "not_covered", "LICENSE_UNAVAILABLE"),
        ("checkout", "not_covered", "LICENSE_UNAVAILABLE"),
        ("checkout", "checkout_denied", "LICENSE_UNAVAILABLE"),
        ("checkout", "checked_out", None),
        ("checkout", "covered", "LICENSE_CHECK_FAILED"),
        ("checkout", "checked_out\nHYDRO_LICENSE=checked_out", "LICENSE_CHECK_FAILED"),
        ("entitlement", "", "LICENSE_CHECK_FAILED"),
    ],
)
def test_snapshot_is_strict_and_never_submits(fake, mode, message, error):
    paths, probe = fake
    probe.side_effect = None
    probe.return_value = {"log": "preamble\nHYDRO_LICENSE=" + message + "\r\n"}
    options = dict(license_check=mode, license_products=["CFD", "CFD"], solver_tag="s")
    preview = jobs.submit_solve(*paths, **options, preflight_only=True)
    report = preview["preflight"]
    assert preview["status"] == "SUCCESS" and report["ready"] == (error is None)
    assert report["license"]["reserved"] is False
    assert report["license"].get("error_code") == error
    assert report["license"]["products"] == ["CFD"]
    assert not jobs.root().exists()
    code = probe.call_args.args[0]
    assert base64.b64encode(paths[0].encode()).decode() in code
    assert "hasProductForFile" in code and "ModelUtil.load" not in code
    assert ("checkoutLicense" in code) == (mode == "checkout")
    assert probe.call_args.kwargs["standalone"] and "source_model" not in probe.call_args.kwargs
    if error:
        denied = jobs.submit_solve(*paths, **options)
        assert denied["error_code"] == error and "job_id" not in denied
        jobs.subprocess.Popen.assert_not_called()


def test_digest_mismatch_prevents_checkout(fake):
    paths, probe = fake
    result = jobs.submit_solve(
        *paths, solver_tag="s", expected_source_sha256="0" * 64, license_check="checkout"
    )
    assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    probe.assert_not_called()
    assert not jobs.root().exists()


@pytest.mark.parametrize("extra", [{}, {"calibration": "direct_3d"}])
def test_small_advisory_fit_cannot_relax_the_memory_guard(fake, extra):
    paths, probe = fake
    profile = {
        "samples": [{"dofs": 1, "peak_bytes": 500}, {"dofs": 2, "peak_bytes": 550}],
        "target_dofs": 4,
        **extra,
    }
    result = jobs.submit_solve(
        *paths, solver_tag="s", memory_profile=profile, license_check="checkout"
    )
    report = result["preflight"]
    assert report["memory_estimate"]["fixed_cost_fit"]["estimated_peak_bytes"] == 650
    if extra:
        assert report["memory_estimate"]["direct_3d_fit"]["estimated_peak_bytes"] < 1234
    assert report["available_memory_bytes"] == 1234 < report["required_memory_bytes"] == 1375
    assert result["error_code"] == "INSUFFICIENT_RESOURCES"
    probe.assert_not_called()
    assert not jobs.root().exists()


def test_resource_precedence_and_publish_only(fake):
    paths, probe = fake
    params = dict(
        solver_tag="s", memory_profile={"samples": [{"peak_bytes": 1000}]}, license_check="checkout"
    )
    bad = jobs.submit_solve(*paths, **params)
    assert bad["error_code"] == "INSUFFICIENT_RESOURCES"
    assert bad["preflight"]["required_memory_bytes"] == 1250
    assert bad["preflight"]["license"]["outcome"] == "skipped_resource_block"
    preview = jobs.submit_solve(
        *paths, **params, min_available_memory_bytes=2000, preflight_only=True
    )
    assert preview["preflight"]["required_memory_bytes"] == 2000
    params.pop("solver_tag")
    report = preflight.check_resources(*map(Path, paths), None, publish_only=True, **params)
    assert report["ready"] and report["license"]["outcome"] == "not_required"
    assert report["memory_estimate"] is None
    probe.assert_not_called()


@pytest.mark.parametrize(
    "opts",
    [
        {"license_check": "fail"},
        {"license_products": ["CFD"]},
        {"license_check": "checkout", "license_products": ['";bad']},
        {"license_check": "entitlement", "license_products": "CFD"},
        {"license_check": "checkout", "memory_profile": {"samples": []}},
    ],
)
def test_bad_options_never_start_a_process(fake, opts):
    paths, probe = fake
    result = jobs.submit_solve(*paths, solver_tag="s", **opts)
    assert result["error_code"] == "INVALID_PARAMETER"
    probe.assert_not_called()


@pytest.mark.parametrize("name", ["manage_study_solver", "create_and_run_study", "run_workflow"])
def test_sync_preflight_rejects_unknown_without_exposing_runtime_errors(fake, name, monkeypatch):
    paths, probe = fake
    probe.side_effect = SolverFailedError("sensitive license endpoint")
    call = Mock(side_effect=AssertionError("Do not solve"))
    monkeypatch.setattr(tools_workflow, "_tb_" + name, call)
    options = (
        {"plan": {}}
        if name == "run_workflow"
        else ({"study_spec": {}} if name == "create_and_run_study" else {})
    )
    result = getattr(tools_workflow, name)(
        source_model=paths[0], output_model=paths[1], license_check="checkout", **options
    )
    assert result["error_code"] == "LICENSE_CHECK_FAILED" and "sensitive" not in str(result)
    call.assert_not_called()


def test_recheck_after_lock_then_recover_and_capture_dofs(fake, monkeypatch):
    paths, probe = fake
    yes = {"log": "HYDRO_LICENSE=checked_out"}
    no = {"log": "HYDRO_LICENSE=checkout_denied"}
    probe.side_effect = [yes, no, no, yes, yes]
    jid = jobs.submit_solve(*paths, solver_tag="s", license_check="checkout")["job_id"]
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "LICENSE_UNAVAILABLE"
    assert failed["recovery"]["action"] == "check_license"
    assert jobs.resume_job(jid)["error_code"] == "LICENSE_UNAVAILABLE"
    assert jobs.get_job_status(jid)["attempt"] == 1
    job_worker.execute_java.assert_not_called()
    assert jobs.resume_job(jid)["attempt"] == 2

    def solver(code, source_model, output_model, **kwargs):
        assert "sol.getSize()" in code
        output_model.write_bytes(b"complete")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
            "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_SOLVER_DOFS=4321\r\n",
        )

    def runner(*args, measurements=None, measure_gpu=False, cores=None, gpu_ids=None):
        assert cores is None  # The probe and the default solve both keep the inherited CPU settings.
        assert measure_gpu is False  # Neither a license probe nor a CPU solve samples GPU counters.
        assert gpu_ids is None  # The default CPU recovery has no explicit CUDA device selection.
        if measurements is not None:
            measurements.update(peak_working_set_bytes=3210)

    monkeypatch.setattr(job_worker, "runner", runner)
    job_worker.execute_java.side_effect = solver
    job_worker.main(jid, 2)
    success = jobs.get_job_status(jid)
    assert success["state"] == "succeeded" and probe.call_count == 5
    assert success["latest_checkpoint"]["memory_sample"] == {"dofs": 4321, "peak_bytes": 3210}
