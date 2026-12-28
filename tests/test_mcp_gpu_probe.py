"""Offline CUDA preflight tests. All driver calls and process launches are simulated."""

import ctypes
import json
import subprocess
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import gpu


@pytest.fixture
def installation(tmp_path, monkeypatch):
    root = tmp_path / "计算 目录"
    win = gpu.sys.platform == "win32"
    arch = "win64" if win else "glnxa64"
    cuda = root / "ext" / "cuda" / arch / ("cudart64_12.dll" if win else "libcudart.so.12")
    cudss = root / "ext" / "cudss" / arch / ("cudss64_0.dll" if win else "libcudss.so.0")
    for path in (cuda, cudss):
        path.parent.mkdir(parents=True)
        path.touch()
    monkeypatch.setattr(gpu, "find_comsol_root", lambda: root)
    monkeypatch.setattr(gpu.shutil, "which", lambda _: "nvidia-smi")
    monkeypatch.setattr(gpu.subprocess, "run", Mock(side_effect=AssertionError("unexpected probe")))
    return cuda, cudss


def _result(count=1):
    return {
        "device_memory": {"device": 0, "free_bytes": 6 << 30, "total_bytes": 8 << 30, "error": None},
        "cuda_runtime": {
            "loadable": True,
            "device_count": count,
            "runtime_version": 12080,
            "driver_api_version": 13000,
            "error": None,
        },
        "cudss": {"loadable": True, "error": None},
    }


def _smi():
    return subprocess.CompletedProcess(["nvidia-smi"], 0, "Fake GPU, 600.01, 8192\n")


def _child(data):
    return subprocess.CompletedProcess([], 0, json.dumps(data))


def test_cpu_and_supplied_capability_never_probe(monkeypatch):
    monkeypatch.setattr(gpu, "inspect", Mock(side_effect=AssertionError("unexpected probe")))
    assert gpu.select("cpu")["capability"]["runtime_probe"] == "skipped"
    assert gpu.select("auto", {})["selected"] == "cpu"
    assert gpu.select("cudss", {"ready": True})["selected"] == "cudss"


@pytest.mark.parametrize(("mask", "count"), [("-1", 0), ("", 0), ("0", 1), ("0,-1,2", 1)])
def test_visibility_comes_from_runtime_not_smi(installation, monkeypatch, mask, count):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", mask)
    gpu.subprocess.run.side_effect = [_smi(), _child(_result(count))]
    report = gpu.inspect()
    assert report["gpu_count"] == 1
    assert report["visible_device_count"] == count
    assert report["ready"] is bool(count)
    assert gpu.select("auto", report)["selected"] == ("cudss" if count else "cpu")
    assert gpu.select("cudss", report)["ready"] is bool(count)
    args, kwargs = gpu.subprocess.run.call_args
    assert args[0][:3] == [gpu.sys.executable, "-I", "-S"]
    assert args[0][-2:] == list(map(str, installation))
    assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == mask
    assert 0 < kwargs["timeout"] <= 15


def test_windows_masked_gpu_returns_cuda_error_no_device(installation):
    result = _result()
    runtime = result["cuda_runtime"]
    del runtime["device_count"]
    runtime.update(error="cudaErrorNoDevice", error_code=100, failed_call="cudaGetDeviceCount")
    gpu.subprocess.run.side_effect = [_smi(), _child(result)]
    report = gpu.inspect()
    assert report["visible_device_count"] == 0 and report["gpu_count"] == 1
    assert report["cuda_runtime"]["error"] == "cudaErrorNoDevice"
    assert report["ready"] is False
    assert report["device_memory"] == dict.fromkeys(("device", "free_bytes", "total_bytes", "error"))


def test_smi_optional_when_cuda_can_enumerate(installation, monkeypatch):
    monkeypatch.setattr(gpu.shutil, "which", lambda _: None)
    gpu.subprocess.run.side_effect = [_child(_result())]
    report = gpu.inspect()
    assert report["ready"]
    assert report["visible_device_count"] == 1
    assert "nvidia-smi_not_found" in report["warnings"]
    assert report["device_memory"] == _result()["device_memory"]


@pytest.mark.parametrize("free_bytes", [0, 6 << 30, 8 << 30])
def test_default_device_memory_is_in_bytes_and_relative_to_cuda_visibility(installation, free_bytes):
    data = _result(2)
    data["device_memory"].update(device=1, free_bytes=free_bytes)
    gpu.subprocess.run.side_effect = [_smi(), _child(data)]
    report = gpu.inspect()
    assert report["device_memory"] == data["device_memory"]
    assert report["gpu_count"] == 1 and report["visible_device_count"] == 2
    assert report["ready"] and not report["warnings"]


@pytest.mark.parametrize(
    "changes",
    [
        None, {"device": 1}, {"device": -1}, {"device": False},
        {"total_bytes": 0, "free_bytes": 0}, {"total_bytes": 1 << 65},
        {"free_bytes": -1}, {"free_bytes": True}, {"free_bytes": 2.5},
        {"free_bytes": 9 << 30}, {"free_bytes": None}, {"free_bytes": "1234"},
        {"error": "cudaMemGetInfo:cudaErrorInitializationError"}, {"error": 123},
    ],
)
def test_unknown_memory_does_not_override_basic_readiness(installation, changes):
    data = _result()
    if changes is None:
        del data["device_memory"]
    else:
        data["device_memory"].update(changes)
    gpu.subprocess.run.side_effect = [_smi(), _child(data)]
    report = gpu.inspect()
    assert report["ready"] and gpu.select("cudss", report)["selected"] == "cudss"
    memory = report["device_memory"]
    assert memory["free_bytes"] is None and memory["total_bytes"] is None
    assert memory["error"] and f"cuda_device_memory_error:{memory['error']}" in report["warnings"]
    if changes and "device" in changes:
        assert memory["device"] is None


def test_missing_library_skips_native_worker(installation):
    installation[1].unlink()
    gpu.subprocess.run.side_effect = [_smi()]
    report = gpu.inspect()
    assert not report["ready"]
    assert report["cudss"]["error"] == "missing_file"
    assert report["runtime_probe"] == "skipped"


@pytest.mark.parametrize(
    ("response", "warning"),
    [
        (subprocess.TimeoutExpired([], 10), "cuda_probe_timeout"),
        (OSError("cannot start"), "cuda_probe_failed"),
        (subprocess.CompletedProcess([], -1, ""), "cuda_probe_exit:-1"),
        (subprocess.CompletedProcess([], 0, "not JSON"), "cuda_probe_failed"),
        (_child({}), "cuda_probe_failed"),
        (_child(None), "cuda_probe_failed"),
    ],
)
def test_failed_native_worker_blocks_cudss(installation, response, warning):
    gpu.subprocess.run.side_effect = [_smi(), response]
    report = gpu.inspect()
    assert not report["ready"]
    assert warning in report["warnings"]
    assert gpu.select("cudss", report)["selected"] is None
    assert gpu.select("auto", report)["selected"] == "cpu"


@pytest.mark.parametrize(
    ("library", "changes"),
    [
        ("cuda_runtime", {"driver_api_version": 0}),
        ("cuda_runtime", {"device_count": "1"}),
        ("cuda_runtime", {"runtime_version": None}),
        ("cuda_runtime", {"error_code": 35, "error": "cudaErrorInsufficientDriver"}),
        ("cudss", {"loadable": False, "error": "missing entry point"}),
    ],
)
def test_rejects_invalid_native_results(installation, library, changes):
    data = _result()
    data[library].update(changes)
    gpu.subprocess.run.side_effect = [_smi(), _child(data)]
    report = gpu.inspect()
    assert not report["ready"]
    for key, value in changes.items():
        assert report[library][key] == value


def _cuda_int(value, code=0):
    def call(pointer):
        ctypes.cast(pointer, ctypes.POINTER(ctypes.c_int))[0] = value
        return code
    return call


def _memory_bytes(free, total):
    ctypes.cast(free, ctypes.POINTER(ctypes.c_size_t))[0] = 6 << 30
    ctypes.cast(total, ctypes.POINTER(ctypes.c_size_t))[0] = 8 << 30
    return 0


@pytest.mark.parametrize("call", ["cudaGetDevice", "cudaMemGetInfo"])
@pytest.mark.parametrize("error", [35, OSError("driver unavailable"), AttributeError("no symbol")])
def test_memory_query_error_or_exception_never_reports_false_zero(call, error):
    runtime = Mock(
        cudaGetDevice=_cuda_int(1),
        cudaMemGetInfo=_memory_bytes,
        cudaGetErrorName=Mock(return_value=b"cudaErrorInsufficientDriver"),
    )
    setattr(runtime, call, Mock(return_value=error) if error == 35 else Mock(side_effect=error))
    memory = gpu._device_memory(runtime)
    assert memory["device"] == (1 if call == "cudaMemGetInfo" else None)
    assert memory["free_bytes"] is None and memory["total_bytes"] is None
    detail = "cudaErrorInsufficientDriver" if error == 35 else type(error).__name__
    assert memory["error"] == f"{call}:{detail}"


@pytest.mark.parametrize("error", [0, 35])
def test_child_reads_cuda_results_and_errors(monkeypatch, error):
    runtime = Mock(
        cudaRuntimeGetVersion=_cuda_int(12080),
        cudaDriverGetVersion=_cuda_int(13000),
        cudaGetDeviceCount=_cuda_int(1, error),
        cudaGetDevice=Mock(side_effect=_cuda_int(0)),
        cudaMemGetInfo=Mock(side_effect=_memory_bytes),
        cudaGetErrorName=Mock(return_value=b"cudaErrorInsufficientDriver"),
    )
    loader = Mock(side_effect=[runtime, Mock()])
    if gpu.sys.platform == "win32":
        monkeypatch.setattr(gpu.os, "add_dll_directory", lambda _: nullcontext())
        monkeypatch.setattr(gpu.ctypes, "WinDLL", loader)
    else:
        monkeypatch.setattr(gpu.ctypes, "CDLL", loader)
    report = gpu._native_probe(Path("cuda"), Path("cudss"))
    assert report["cudss"]["loadable"]
    info = report["cuda_runtime"]
    assert info["runtime_version"] == 12080
    assert info["driver_api_version"] == 13000
    if error:
        runtime.cudaGetDevice.assert_not_called()
        runtime.cudaMemGetInfo.assert_not_called()
        assert info["error_code"] == 35
        assert info["failed_call"] == "cudaGetDeviceCount"
        assert info["error"] == "cudaErrorInsufficientDriver"
        assert "device_count" not in info
    else:
        assert report["device_memory"] == _result()["device_memory"]
        assert runtime.cudaMemGetInfo.argtypes == [ctypes.POINTER(ctypes.c_size_t)] * 2
        assert info["device_count"] == 1
        assert info["error"] is None
