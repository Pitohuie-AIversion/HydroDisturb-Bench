"""GPU admission, independent host RAM checks, and backend persistence without COMSOL."""

from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import gpu, gpu_memory, job_worker, jobs, preflight


def capability(free=400):
    return {
        "ready": True, "visible_device_count": 1,
        "device_memory": {"device": 0, "free_bytes": free, "total_bytes": 1024, "error": None},
    }


@pytest.fixture
def args(monkeypatch, tmp_path):
    source = tmp_path / "duct.mph"
    source.write_bytes(b"fixture")
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(gpu, "inspect", Mock(return_value=capability()))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    monkeypatch.setattr(preflight.license_probe, "probe", Mock(side_effect=AssertionError("No license JVM")))
    monkeypatch.setattr(preflight, "_available_memory", lambda: 1_000)
    return dict(
        source_model=str(source), output_model=str(tmp_path / "result.mph"), solver_tag="sol1",
    )


@pytest.mark.parametrize("limit", [-1, True, 1.5, 2**63, "100"])
def test_bad_floor_precedes_gpu_probe(args, limit):
    result = jobs.submit_solve(**args, solver_backend="auto", min_free_gpu_memory_bytes=limit)
    assert result["error_code"] == "INVALID_PARAMETER"
    gpu.inspect.assert_not_called()


@pytest.mark.parametrize("profile", [
    {"samples": [{"peak_bytes": 99}]},
    {"samples": [{"gpu_peak_bytes": False}]},
    {"samples": [{"gpu_peak_bytes": 90}], "target_dofs": 4},
    {"samples": [{"gpu_peak_bytes": 90}], "safety_factor": 0.9},
    {"samples": [{"gpu_peak_bytes": 2**62}], "safety_factor": 2},
    {"samples": [{"gpu_peak_bytes": 2}], "calibration": "transient"},
    {"samples": []}, {},
])
def test_no_host_samples_or_malformed_profiles(args, profile):
    result = jobs.submit_solve(**args, solver_backend="cudss", gpu_memory_profile=profile)
    assert result["error_code"] == "INVALID_PARAMETER"
    gpu.inspect.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def test_profile_projected_separately_from_ram(args):
    report = jobs.submit_solve(
        **args, preflight_only=True, solver_backend="cudss", min_free_gpu_memory_bytes=300,
        memory_profile={"samples": [{"peak_bytes": 640}]},
        gpu_memory_profile={
            "samples": [{"dofs": 100, "gpu_peak_bytes": 80}], "target_dofs": 200,
        },
    )["preflight"]
    assert report["required_gpu_memory_bytes"] == 400
    assert report["gpu_memory_estimate"]["estimated_peak_bytes"] == 320
    assert report["required_memory_bytes"] == 800 and report["ready"]
    assert report["solver_backend_selected"] == "cudss"
    assert report["gpu_memory_estimate"]["scope"] == "cudss_device_memory"
    gpu.inspect.assert_called_once_with()


@pytest.mark.parametrize("free", [0, None, 299])
def test_shortfall_or_unknown_blocks_cudss_before_license_but_auto_falls_back(args, free):
    gpu.inspect.return_value = capability(free)
    request = dict(args, min_free_gpu_memory_bytes=300,
                   gpu_memory_profile={"samples": [{"gpu_peak_bytes": 100}]})
    strict = dict(request, solver_backend="cudss", license_check="checkout")
    preview = jobs.submit_solve(**strict, preflight_only=True)
    assert preview["status"] == "SUCCESS"
    report = preview["preflight"]
    assert report["required_gpu_memory_bytes"] == 300 and not report["ready"]
    assert report["solver_backend_selected"] is None
    assert report["license"]["outcome"] == "skipped_resource_block"
    assert jobs.submit_solve(**strict)["error_code"] == "INSUFFICIENT_RESOURCES"
    preflight.license_probe.probe.assert_not_called()
    assert not jobs.root().exists()
    fallback = jobs.submit_solve(**request, solver_backend="auto")
    assert fallback["solver_backend_requested"] == "auto"
    assert fallback["solver_backend"] == "cpu"
    assert "Free GPU memory" in fallback["solver_backend_reason"]
    assert any("auto_fallback" in w for w in fallback["preflight"]["warnings"])


def test_cpu_and_publication_skip_gpu(args):
    assert jobs.submit_solve(**args, min_free_gpu_memory_bytes=1)["error_code"] == "INVALID_PARAMETER"
    assert jobs.submit_solve(**args, preflight_only=True)["preflight"]["ready"]
    publication = preflight.check_resources(
        None, None, None, solver_backend="cudss", min_free_gpu_memory_bytes=10**12, publish_only=True,
    )
    assert publication["ready"] and publication["required_gpu_memory_bytes"] is None
    gpu.inspect.assert_not_called()


def test_pinned_auto_cannot_switch_on_queue_shortfall_or_resume(args):
    ticket = jobs.submit_solve(**args, solver_backend="auto", min_free_gpu_memory_bytes=400)
    assert ticket["solver_backend"] == "cudss"
    gpu.inspect.return_value = capability(399)
    jid = ticket["job_id"]
    job_worker.main(jid, 1)
    stopped = jobs.get_job_status(jid)
    assert stopped["state"] == "failed" and stopped["completed"] == 0
    assert stopped["recovery"]["action"] == "check_gpu_memory"
    assert stopped["job_error_code"] == "INSUFFICIENT_RESOURCES"
    assert not jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    assert jobs.resume_job(jid)["error_code"] == "INSUFFICIENT_RESOURCES"
    job_worker.execute_java.assert_not_called()
    gpu.inspect.return_value = capability(400)
    resumed = jobs.resume_job(jid, preflight_only=True)
    assert resumed["solver_backend"] == "cudss" and resumed["preflight"]["ready"]


def test_exact_target_preserves_measured_envelope():
    fit = gpu_memory.estimate({
        "samples": [{"gpu_peak_bytes": n, "dofs": d} for n, d in [(10, 1), (8, 2), (25, 4)]],
        "target_dofs": 2,
    })
    assert fit["estimated_peak_bytes"] == 10
    assert fit["recommended_available_bytes"] == 13


def test_direct_3d_is_advisory_and_repeated_samples_keep_the_same_floor():
    profile = {
        "samples": [
            {"gpu_peak_bytes": 120, "dofs": 100},
            {"gpu_peak_bytes": 160, "dofs": 200},
            {"gpu_peak_bytes": 140, "dofs": 200},
        ],
        "target_dofs": 300,
    }
    basic = gpu_memory.estimate(profile)
    fit = gpu_memory.estimate(dict(profile, calibration="direct_3d"))
    assert fit["direct_3d_fit"]["advisory_only"]
    assert fit["direct_3d_fit"]["repeated_dof_count"] == 1
    assert fit["recommended_available_bytes"] == basic["recommended_available_bytes"] == 300


def test_only_trusted_gpu_sample_peaks_are_summarized():
    first = dict(
        index=1, solver_backend="cudss", solver_backend_evidence="cudss_log_and_settings",
        gpu_memory_sampled_peak_bytes=33, gpu_memory_sample_scope="windows_java_process_dedicated_all_adapters",
    )
    pending = {"plan": [{}, {}], "checkpoints": [first]}
    assert gpu_memory.checkpoint_summary(pending)["all_stages_measured"] is False
    second = dict(first, index=2, gpu_memory_sampled_peak_bytes=42)
    pending["checkpoints"].append(second)
    summary = gpu_memory.checkpoint_summary(pending)
    assert summary["peak_stage_index"] == 2 and summary["all_stages_measured"]
    first["gpu_memory_sampling_error"] = "no data"
    second["solver_backend_evidence"] = "settings_only"
    assert gpu_memory.checkpoint_summary(pending) is None
