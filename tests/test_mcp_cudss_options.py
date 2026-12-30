"""No JVM is launched by these device-selection and saved-evidence tests."""

import copy
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import cudss_options as opts
from hydro_disturb_bench.mcp import (
    gpu,
    job_worker,
    jobs,
    run_comparison,
    solver_backend,
    time_convergence,
)

submit = _submit


def card(n=1, free=900):
    return dict(ready=True, visible_device_count=n,
                device_memory=dict(device=0, free_bytes=free, total_bytes=1000, error=None))


@pytest.fixture
def request_args(tmp_path, monkeypatch):
    src = tmp_path / "flow.mph"
    src.write_bytes(b"fixture")
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(gpu, "inspect", Mock(return_value=card()))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock(side_effect=AssertionError("unexpected launch")))
    return dict(source_model=str(src), output_model=str(tmp_path / "new.mph"), solver_tag="sol1",
                solver_backend="cudss", preflight_only=True)


@pytest.mark.parametrize("bad", [
    {"gpu_ids": []}, {"gpu_ids": [0, 0]}, {"gpu_ids": [-1]}, {"gpu_ids": [True]},
    {"gpu_ids": [0], "use_multiple_gpus": True}, {"gpu_ids": [1, 2], "use_multiple_gpus": False},
    {"gpu_memory_fraction": 0}, {"gpu_memory_fraction": 1.1}, {"gpu_memory_fraction": True},
    {"gpu_memory_fraction": float("nan")}, {"hybrid_memory_mode": "sometimes"},
    {"hybrid_memory_mode": "never", "gpu_memory_fraction": .8}, {"hybrid_compute": 1},
    {"solver_backend": "cpu", "hybrid_compute": True}, {"solver_backend": "auto", "gpu_ids": [0]},
    {"precision": "single"},
])
def test_invalid_controls_fail_before_probing(request_args, bad):
    result = jobs.submit_solve(**{**request_args, **bad})
    assert result["error_code"] == "INVALID_PARAMETER"
    gpu.inspect.assert_not_called()


def test_one_card_cannot_satisfy_multi(request_args):
    for fields in (dict(use_multiple_gpus=True), dict(gpu_ids=[0, 1]), dict(gpu_ids=[1])):
        result = jobs.submit_solve(**request_args, **fields)
        assert not result["preflight"]["ready"]
        assert result["preflight"]["solver_backend_selected"] is None
        assert "visible CUDA" in str(result["preflight"]["blockers"])
    jobs.subprocess.Popen.assert_not_called()


def test_mask_and_per_device_floor(request_args, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "5,3,2")
    gpu.inspect.side_effect = [card(3), card(2), card(1, 100)]
    report = jobs.submit_solve(**request_args, gpu_ids=[2, 0], min_free_gpu_memory_bytes=200)["preflight"]
    assert not report["ready"]
    assert "GPU 0" in str(report["blockers"])
    assert gpu.inspect.call_args_list == [call(), call(device_mask="2,5"), call(device_mask="5")]
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "5,3,2"


def test_multi_success_and_java_readback(request_args):
    gpu.inspect.return_value = card(2)
    result = jobs.submit_solve(**request_args, gpu_ids=[0, 1], hybrid_compute=True, gpu_memory_fraction=.9)
    assert result["preflight"]["ready"]
    options = result[opts.KEY]
    assert options == result["preflight"][opts.KEY]
    assert options["use_multiple_gpus"] and options["hybrid_memory_mode"] == "auto"
    code = job_worker._solve_code(dict(solver="sol1", solver_backend="cudss", gpu_options=options))
    for name, value in (("cudssmemoryfactor", "0.9"), ("cudssusehybridcompute", '"on"'),
                        ("cudssmultigpusinglenode", '"on"'), ("cudssusermemorylimitactive", '"off"')):
        assert f'set("{name}", {value})' in code
        assert code.count(name + " readback mismatch") == 2
    assert code.index("sol.runAll()") < code.index(opts.MARKER)
    assert 'System.getenv("CUDA_VISIBLE_DEVICES")' in code


def test_preserve_defaults_and_mask(monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-A, GPU-B")
    assert opts.device_mask([1]) == "GPU-B"
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    with pytest.raises(ValueError):
        opts.device_mask([0])
    code = job_worker._solve_code(dict(study="s1", solver_backend="cudss"))
    assert 'set("cudssmultigpusinglenode", "off")' in code
    assert 'set("cudssusehybridcompute", "off")' in code
    assert "cudssmemoryfactor" not in code and opts.MARKER not in code


def test_checkpoint_binding():
    opts0 = opts.normalize({"gpu_memory_fraction": .9}, "cudss")
    row = {opts.KEY: opts0}
    job = dict(solver_backend="cudss", resource_limits=row, plan=[row], checkpoints=[row], **row)
    opts.verify_plan(job)
    before = solver_backend.evidence_digest(row)
    cp = copy.deepcopy(row)
    cp[opts.KEY]["gpu_memory_fraction"] = .8
    assert solver_backend.evidence_digest(cp) != before
    with pytest.raises(ModelValidationError):
        opts.verify_plan(dict(job, checkpoints=[cp]))
    marker = opts.MARKER + json.dumps(opts0, sort_keys=True, separators=(",", ":"))
    opts.verify_marker(row, marker)
    for bad in ("", marker + "\n" + marker, marker.replace("0.9", "0.8")):
        with pytest.raises(ModelValidationError):
            opts.verify_marker(row, bad)


def test_different_gpu_options_do_not_count_as_identical_replicates():
    def level(label, fraction):
        return SimpleNamespace(job={
            "job_id": label, "solver_backend": "cudss",
            opts.KEY: opts.normalize({"gpu_memory_fraction": fraction}, "cudss"),
        })

    a, b = level("a", .8), level("b", .9)
    with pytest.raises(ModelValidationError, match="matching GPU options"):
        run_comparison.repeatability([a, b], 1e-4, None)
    for mode in ("time", "mesh"):
        with pytest.raises(ModelValidationError, match="GPU options differ"):
            time_convergence.match(a, b, mode=mode)


def test_resume_requires_gpu_evidence_and_preserves_settings(submit, monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(gpu, "inspect", Mock(return_value=card()))
    ticket = submit(solver_backend="cudss", gpu_ids=[0], gpu_memory_fraction=.9,
                    hybrid_compute=True, quality_checks=[DROP])
    jid, options = ticket["job_id"], ticket[opts.KEY]
    evidence = opts.MARKER + json.dumps(options, sort_keys=True, separators=(",", ":")) + "\n"
    first, second = (TIMES[:3], PRESSURE[:3]), (TIMES[2:], PRESSURE[2:])

    def simulation(*cases):
        simulate = _solver(*(stage for stage, _ in cases))
        markers = iter(marker for _, marker in cases)

        def solve(code, **kwargs):
            result = simulate(code, **kwargs)
            log = "Using cuDSS.\n" + next(markers) + result["log"].replace("BACKEND=cpu", "BACKEND=cudss")
            kwargs["output_model"].with_suffix(".log").write_bytes(log.encode("ascii"))
            return dict(result, log=log)

        return solve

    job_worker.execute_java.side_effect = simulation((first, evidence), (second, ""))
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["completed"] == 1, state
    original = state["latest_checkpoint"]
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview[opts.KEY] == preview["preflight"][opts.KEY] == options
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.execute_java.side_effect = simulation((second, evidence))
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    accepted = jobs.list_checkpoints(jid)["checkpoints"]
    assert accepted[0] == original
    for cp in accepted:
        page = jobs.read_checkpoint_series(jid, cp["index"], DROP["name"])
        assert page[opts.KEY] == cp[opts.KEY] == options
