"""Offline contracts for the local CUDA/cuDSS backend selection."""

import hashlib
import inspect
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java import bridge
from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import gpu, identity, jobs, model_guard, reference_run, solver_backend
from hydro_disturb_bench.mcp.job_worker import _solve_code
from hydro_disturb_bench.mcp.jobs import submit_solve


def test_solver_backend_validation_and_selection(monkeypatch):
    assert gpu.validate_backend("cpu") == "cpu"
    assert gpu.validate_backend("cudss") == "cudss"
    assert gpu.validate_backend("auto") == "auto"
    try:
        gpu.validate_backend("cuda")
    except ValueError as exc:
        assert "solver_backend" in str(exc)
    else:
        raise AssertionError("invalid backend was accepted")

    unavailable = {"ready": False, "warnings": ["test"]}
    explicit = gpu.select("cudss", unavailable)
    assert explicit["ready"] is False and explicit["selected"] is None
    fallback = gpu.select("auto", unavailable)
    assert fallback["ready"] is True and fallback["selected"] == "cpu"


def test_submit_schema_exposes_backend():
    parameter = inspect.signature(submit_solve).parameters["solver_backend"]
    assert parameter.default == "cpu"
    assert "Literal" in str(parameter.annotation)


def test_worker_configures_and_reads_back_cudss():
    code = _solve_code({"solver": "sol1", "solver_backend": "cudss"})
    assert 'set("linsolver", "cudss")' in code
    assert 'set("cudssprecision", "double")' in code
    assert "cuDSS linsolver readback mismatch" in code
    assert "HYDRO_SOLVER_BACKEND=" in code
    assert code.index("sol.runAll();") < code.rindex("cuDSS linsolver readback mismatch")
    assert code.index("sol.isEmpty()") < code.index("HYDRO_SOLVER_BACKEND=")
    assert code.count("HYDRO_SOLVER_BACKEND=") == 1
    assert "hdRoutes" in code and "hdSub.isActive()" in code
    assert "if (!hdStep.isActive()) continue" in code
    assert 'getString("cudssprecision")' in code


def test_child_environment_contains_bundled_cuda_dirs(tmp_path, monkeypatch):
    root = tmp_path / "COMSOL"
    (root / "ext" / "cuda" / "win64").mkdir(parents=True)
    (root / "ext" / "cudss" / "win64").mkdir(parents=True)
    monkeypatch.setattr(bridge.sys, "platform", "win32")
    env = bridge._comsol_cuda_env(root, {"PATH": "BASE"})
    assert str(root / "ext" / "cuda" / "win64") in env["PATH"]
    assert str(root / "ext" / "cudss" / "win64") in env["PATH"]
    assert env["PATH"].endswith("BASE")

@pytest.fixture
def request_args(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs, "launch", lambda d, j: j)
    monkeypatch.setattr(model_guard, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    monkeypatch.setattr(gpu, "inspect", Mock(side_effect=AssertionError("No GPU probe")))
    path = tmp_path / "source.mph"
    path.write_bytes(b"source")
    return dict(
        source_model=str(path), output_model=str(tmp_path / "out.mph"),
        solver_tag="sol1", time_points_s=[0.0, 1.0, 2.0], checkpoint_every=1,
    )


def test_one_probe_pins_auto_for_every_stage(request_args):
    gpu.inspect.side_effect = [{"ready": True}, {"ready": False}]
    ticket = submit_solve(**request_args, solver_backend="auto")
    assert ticket["solver_backend_requested"] == "auto"
    assert ticket["solver_backend"] == "cudss"
    assert all(s["solver_backend"] == "cudss" for s in ticket["plan"])
    gpu.inspect.assert_called_once_with()
    ticket["plan"][1]["solver_backend"] = "cpu"
    with pytest.raises(ModelValidationError, match="backend"):
        jobs.verify_accepted_results(ticket)


def test_no_gpu_probe_on_cpu_stale_session_or_changed_input(request_args, monkeypatch):
    assert submit_solve(**request_args, preflight_only=True)["preflight"]["ready"]
    args = dict(request_args, solver_backend="cudss", preflight_only=True)
    rejected = submit_solve(**args, expected_source_sha256="3" * 64)
    assert rejected["error_code"] == "MODEL_VALIDATION_FAILED"
    monkeypatch.setattr(identity, "_source_digest", lambda _: "a" * 64)
    assert submit_solve(**args)["action"] == "reconnect_mcp"
    gpu.inspect.assert_not_called()


def test_unavailable_gpu_preview_and_rejection_do_not_create_job(request_args):
    gpu.inspect.side_effect = lambda: {"ready": False, "visible_device_count": 0}
    args = dict(request_args, solver_backend="cudss", license_check="checkout")
    preview = submit_solve(**args, preflight_only=True)
    assert preview["status"] == "SUCCESS" and preview["preflight"]["ready"] is False
    assert preview["preflight"]["solver_backend_selected"] is None
    assert preview["preflight"]["license"]["outcome"] == "skipped_resource_block"
    rejected = submit_solve(**args)
    assert rejected["error_code"] == "INSUFFICIENT_RESOURCES"
    assert not jobs.root().exists()
    fallback = submit_solve(**request_args, solver_backend="auto")
    assert fallback["solver_backend_reason"] and fallback["solver_backend"] == "cpu"
    assert all(s["solver_backend"] == "cpu" for s in fallback["plan"])


@pytest.mark.parametrize("backend", ["auto", "cudss"])
def test_unselected_direct_on_visible_gpu(request_args, backend):
    gpu.inspect.side_effect = lambda: {"ready": True}
    model_guard.execute_java.side_effect = lambda code, **kw: {
        "source_sha256": jobs.compute_file_hash(kw["source_model"]),
        "log": f"HYDRO_SOLVER_ROUTES=0 0 0 0 0 0 {'a' * 64} -\n"
        "HYDRO_DIRECT=false\nHYDRO_MODEL=1 1 1 1 0 0 0 0\nHYDRO_MODEL_END\n",
    }
    args = dict(request_args, model_check="structure", solver_backend=backend)
    result = submit_solve(**args)
    if backend == "cudss":
        assert result["error_code"] == "MODEL_VALIDATION_FAILED"
        assert "no_selected_direct_solver" in result["preflight"]["blockers"]
        assert result["preflight"]["solver_backend_selected"] is None
        assert result["preflight"]["solver_backend_reason"] == "no_selected_direct_solver"
        assert not jobs.root().exists()
    else:
        assert result["solver_backend"] == "cpu"
        assert result["solver_backend_reason"] == "no_selected_direct_solver"
        assert all(s["solver_backend"] == "cpu" for s in result["plan"])


@pytest.mark.parametrize("line", [
    "", "cpu direct_nodes=1", "cudss direct_nodes=0", "cudss direct_nodes=-1",
    "cudss direct_nodes=1\nHYDRO_SOLVER_BACKEND=cudss direct_nodes=1",
])
def test_malformed_or_wrong_gpu_readback_is_not_accepted(line):
    with pytest.raises(ModelValidationError, match="backend"):
        solver_backend.direct_count("HYDRO_SOLVER_BACKEND=" + line if line else "", "cudss")
    assert solver_backend.direct_count("HYDRO_SOLVER_BACKEND=cpu direct_nodes=0", "cpu") == 0


@pytest.mark.parametrize("cp", [
    {}, {"solver_backend": "cpu"}, {"solver_backend": "cudss"},
    {"solver_backend": "cudss", "solver_backend_direct_nodes": 0},
    {"solver_backend": "cudss", "solver_backend_direct_nodes": True},
])
def test_gpu_recovery_requires_matching_checkpoint(cp):
    job = dict(solver_backend="cudss", plan=[{"solver_backend": "cudss"}], checkpoints=[cp])
    with pytest.raises(ModelValidationError, match="backend"):
        jobs.verify_accepted_results(job)
    jobs.verify_accepted_results({"plan": [{}], "checkpoints": [{}]})


def test_legacy_cpu_series_digest_and_gpu_separation():
    stage = dict(times=[0.0, 1.0], solver="sol1")
    digest = reference_run.series_digest(stage, [], [])
    assert digest == hashlib.sha256(b'[[0.0,1.0],["sol1",null,null,null],[]]').hexdigest()
    cpu = reference_run.series_digest(dict(stage, solver_backend="cpu"), [], [])
    gpu_hash = reference_run.series_digest(dict(stage, solver_backend="cudss"), [], [])
    assert gpu_hash not in (digest, cpu)


@pytest.mark.parametrize("banner", ["正在使用 cuDSS。", "Using cuDSS."])
def test_native_solver_banner_outside_log_tail(tmp_path, banner):
    log = tmp_path / "progress.log"
    log.write_text(banner + "\r\n" + "z" * 400_000, encoding="utf-8")
    assert solver_backend.runtime_evidence(log, "cudss") == "cudss_log_and_settings"
    with pytest.raises(ModelValidationError, match="CPU"):
        solver_backend.runtime_evidence(log, "cpu")


def test_solver_readback_is_not_runtime_evidence(tmp_path):
    log = tmp_path / "progress.log"
    log.write_text(
        "HYDRO_SOLVER_BACKEND=cudss direct_nodes=1\n"
        "Failed to start cuDSS\nNot Using cuDSS.\nGPU 0 available\n", encoding="utf-8",
    )
    assert solver_backend.runtime_evidence(log, "cudss") == "settings_only"


@pytest.mark.parametrize(("message", "symptom", "action"), [
    ("No CUDA runtime found", "cuda_unavailable", "check_cuda_environment"),
    ("GPU 显存不足", "gpu_memory_exhausted", "check_gpu_memory"),
    ("CUDA_ERROR_OUT_OF_MEMORY", "gpu_memory_exhausted", "check_gpu_memory"),
    ("No selected Direct solver for cuDSS", "no_selected_direct_solver", "check_direct_solver"),
])
def test_gpu_recovery_messages(message, symptom, action):
    from hydro_disturb_bench.mcp import solve_diagnosis

    diagnosis = solve_diagnosis.diagnose("SOLVER_FAILED", message)
    assert symptom in diagnosis["symptoms"]
    assert solve_diagnosis.recovery_action(diagnosis["symptoms"]) == action


def test_gpu_study_verifies_attached_solvers_after_running():
    code = _solve_code({"study": "pulse", "solver_backend": "cudss"})
    before, after = code.split("study.runNoGen();")
    assert 'getSolverSequences("All")' in before and ".isAttached()" in before
    assert 'getSolverSequences("All")' in after and ".isAttached()" in after
    assert "HYDRO_SOLVER_BACKEND=" not in before and "HYDRO_SOLVER_BACKEND=" in after
    assert "hdConfigured.equals(hdNodes.keySet())" in after
