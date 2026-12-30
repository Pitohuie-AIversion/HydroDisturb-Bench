"""Local NVIDIA CUDA/cuDSS capability checks for COMSOL solver backends."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal

if __name__ != "__main__":  # The isolated worker needs only the standard library.
    from ..comsol_java.bridge import find_comsol_root

SolverBackend = Literal["cpu", "cudss", "auto"]
BACKENDS = ("cpu", "cudss", "auto")


def validate_backend(value: str) -> SolverBackend:
    if value not in BACKENDS:
        raise ValueError("solver_backend must be cpu, cudss or auto")
    return value  # type: ignore[return-value]


def _cuda_error_name(runtime: Any, status: int) -> str:
    runtime.cudaGetErrorName.argtypes = [ctypes.c_int]
    runtime.cudaGetErrorName.restype = ctypes.c_char_p
    message = runtime.cudaGetErrorName(status) or b"unknown_cuda_error"
    return message.decode("ascii", "replace")


def _cuda_info(runtime: Any) -> dict[str, Any]:
    """Query the CUDA view of devices, which can differ from nvidia-smi."""
    info: dict[str, Any] = {}
    for name, key in (
        ("cudaRuntimeGetVersion", "runtime_version"),
        ("cudaDriverGetVersion", "driver_api_version"),
        ("cudaGetDeviceCount", "device_count"),
    ):
        function = getattr(runtime, name)
        function.argtypes = [ctypes.POINTER(ctypes.c_int)]
        function.restype = ctypes.c_int
        value = ctypes.c_int()
        status = function(ctypes.byref(value))
        if status:
            info.update(error=_cuda_error_name(runtime, status), error_code=status, failed_call=name)
            break
        info[key] = value.value
    return info


def _unknown_memory() -> dict[str, Any]:
    return {"device": None, "free_bytes": None, "total_bytes": None, "error": None}


def _device_memory(runtime: Any) -> dict[str, Any]:
    """Read the calling thread's CUDA ordinal and byte counts in the probe process."""
    memory = _unknown_memory()
    call = "cudaGetDevice"
    try:
        runtime.cudaGetDevice.argtypes = [ctypes.POINTER(ctypes.c_int)]
        runtime.cudaGetDevice.restype = ctypes.c_int
        device = ctypes.c_int()
        status = runtime.cudaGetDevice(ctypes.byref(device))
        if not status:
            memory["device"] = device.value
            call = "cudaMemGetInfo"
            runtime.cudaMemGetInfo.argtypes = [ctypes.POINTER(ctypes.c_size_t)] * 2
            runtime.cudaMemGetInfo.restype = ctypes.c_int
            free, total = ctypes.c_size_t(), ctypes.c_size_t()
            status = runtime.cudaMemGetInfo(ctypes.byref(free), ctypes.byref(total))
            if not status:
                memory.update(free_bytes=free.value, total_bytes=total.value)
                return memory
        memory["error"] = f"{call}:{_cuda_error_name(runtime, status)}"
    except (AttributeError, OSError, TypeError, ValueError, RuntimeError, ctypes.ArgumentError) as exc:
        # Memory information is optional for the basic CUDA availability check.
        memory["error"] = f"{call}:{type(exc).__name__}"
    return memory


def _checked_memory(raw: Any, count: int) -> dict[str, Any]:
    """Accept an ordinal relative to CUDA_VISIBLE_DEVICES, never an nvidia-smi index."""
    memory = _unknown_memory()
    if not isinstance(raw, dict):
        memory["error"] = "missing_memory_report"
        return memory
    device, free, total = raw.get("device"), raw.get("free_bytes"), raw.get("total_bytes")
    if type(device) is int and 0 <= device < count:
        memory["device"] = device
    error = raw.get("error")
    if isinstance(error, str) and error:
        memory["error"] = error[:256]
    elif (
        error is not None or memory["device"] is None
        or type(free) is not int or type(total) is not int
        or not (0 <= free <= total and 0 < total <= ctypes.c_size_t(-1).value)
    ):
        memory["error"] = "invalid_memory_report"
    else:
        memory.update(free_bytes=free, total_bytes=total)
    return memory


def _native_probe(cuda: Path, cudss: Path) -> dict[str, Any]:
    """Child only. Keep DLL directories and both libraries live through enumeration."""
    libraries = {}
    result: dict[str, Any] = {}
    with ExitStack() as stack:
        if sys.platform == "win32":
            for directory in (cuda.parent, cudss.parent):
                stack.enter_context(os.add_dll_directory(str(directory)))
        loader = ctypes.WinDLL if sys.platform == "win32" else ctypes.CDLL
        for name, path in (("cuda_runtime", cuda), ("cudss", cudss)):
            try:
                libraries[name] = loader(str(path))
                if name == "cudss":
                    # Check the public entry point without allocating a solver handle.
                    getattr(libraries[name], "cudssCreate")
                result[name] = {"loadable": True, "error": None}
            except (OSError, AttributeError) as exc:
                result[name] = {"loadable": False, "error": str(exc)[:256]}
        if "cuda_runtime" in libraries:
            try:
                result["cuda_runtime"].update(_cuda_info(libraries["cuda_runtime"]))
            except (OSError, AttributeError) as exc:
                result["cuda_runtime"]["error"] = str(exc)[:256]
            if result["cuda_runtime"].get("device_count", 0) > 0:
                result["device_memory"] = _device_memory(libraries["cuda_runtime"])
    return result


def _run_probe(cuda: Path, cudss: Path, report: dict[str, Any], device_mask: str | None = None) -> None:
    """Isolate native driver failures and preserve the job's device visibility mask."""
    env = os.environ.copy()
    if device_mask is not None:
        env["CUDA_VISIBLE_DEVICES"] = device_mask
    if sys.platform != "win32":
        paths = [str(cuda.parent), str(cudss.parent)]
        if env.get("LD_LIBRARY_PATH"):
            paths.append(env["LD_LIBRARY_PATH"])
        env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
    report["runtime_probe"] = "cudaGetDeviceCount"
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-S", str(Path(__file__).resolve()), str(cuda), str(cudss)],
            capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=10, check=False,
        )
        if completed.returncode:
            report["warnings"].append(f"cuda_probe_exit:{completed.returncode}")
            return
        data = json.loads(completed.stdout)
        for name in ("cuda_runtime", "cudss"):
            if not isinstance(data[name], dict) or type(data[name]["loadable"]) is not bool:
                raise ValueError
            report[name].update(data[name])
    except subprocess.TimeoutExpired:
        report["warnings"].append("cuda_probe_timeout")
        return
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        report["warnings"].append("cuda_probe_failed")
        return

    runtime = report["cuda_runtime"]
    for name in ("cuda_runtime", "cudss"):
        if report[name].get("error"):
            report["warnings"].append(f"{name}_error:{report[name]['error']}")
    # With CUDA_VISIBLE_DEVICES=-1 some Windows runtimes return cudaErrorNoDevice
    # rather than a successful zero count. Retain the native error as well.
    count = 0 if runtime.get("error") == "cudaErrorNoDevice" else runtime.get("device_count")
    if type(count) is int and count >= 0:
        report["visible_device_count"] = count
        if not count:
            report["warnings"].append("cuda_no_visible_device")
        else:
            memory = _checked_memory(data.get("device_memory"), count)
            report["device_memory"] = memory
            if memory["error"]:
                report["warnings"].append(f"cuda_device_memory_error:{memory['error']}")
    versions = [runtime.get(key) for key in ("runtime_version", "driver_api_version")]
    report["ready"] = bool(
        runtime["loadable"] and report["cudss"]["loadable"]
        and not runtime.get("error") and not report["cudss"].get("error")
        and report["visible_device_count"]
        and all(type(v) is int and v > 0 for v in versions)
    )


def inspect(*, device_mask: str | None = None) -> dict[str, Any]:
    """Inspect host GPU, bundled libraries and loadability without solving a model."""
    report: dict[str, Any] = {
        "backend": "cudss",
        "platform": sys.platform,
        "nvidia_smi": shutil.which("nvidia-smi"),
        "gpu_count": 0,
        "visible_device_count": None,
        "device_memory": _unknown_memory(),
        "runtime_probe": "skipped",
        "gpus": [],
        "driver_version": None,
        "comsol_root": None,
        "cuda_runtime": {"path": None, "present": False, "loadable": False},
        "cudss": {"path": None, "present": False, "loadable": False},
        "ready": False,
        "warnings": [],
    }
    command = report["nvidia_smi"]
    if command:
        try:
            completed = subprocess.run(
                [
                    command,
                    "--query-gpu=name,driver_version,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            if completed.returncode == 0:
                for row in completed.stdout.splitlines():
                    fields = [item.strip() for item in row.split(",")]
                    if len(fields) >= 3:
                        report["gpus"].append(
                            {"name": fields[0], "driver_version": fields[1], "memory_mib": fields[2]}
                        )
                report["gpu_count"] = len(report["gpus"])
                if report["gpus"]:
                    report["driver_version"] = report["gpus"][0]["driver_version"]
            else:
                report["warnings"].append("nvidia-smi_failed")
        except (OSError, subprocess.SubprocessError, ValueError):
            report["warnings"].append("nvidia-smi_unavailable")
    else:
        report["warnings"].append("nvidia-smi_not_found")

    try:
        root = find_comsol_root().absolute()
    except Exception as exc:
        report["warnings"].append(f"comsol_root_unavailable:{type(exc).__name__}")
        return report
    report["comsol_root"] = str(root)
    cuda_dir = root / "ext" / "cuda" / ("win64" if sys.platform == "win32" else "glnxa64")
    cudss_dir = root / "ext" / "cudss" / ("win64" if sys.platform == "win32" else "glnxa64")
    cuda_name = "cudart64_12.dll" if sys.platform == "win32" else "libcudart.so"
    cudss_name = "cudss64_0.dll" if sys.platform == "win32" else "libcudss.so"
    cuda_path, cudss_path = cuda_dir / cuda_name, cudss_dir / cudss_name
    if sys.platform != "win32":
        if not cuda_path.is_file() and (cuda_dir / "libcudart.so.12").is_file():
            cuda_path = cuda_dir / "libcudart.so.12"
        if not cudss_path.is_file() and (cudss_dir / "libcudss.so.0").is_file():
            cudss_path = cudss_dir / "libcudss.so.0"
    for name, path in (("cuda_runtime", cuda_path), ("cudss", cudss_path)):
        present = path.is_file()
        report[name].update(path=str(path), present=present, error=None if present else "missing_file")
        if not present:
            report["warnings"].append(f"{name}_missing_file")
    if report["cuda_runtime"]["present"] and report["cudss"]["present"]:
        _run_probe(cuda_path, cudss_path, report, device_mask)
    if not report["ready"]:
        report["warnings"].append("cuda_cudss_host_prerequisites_missing")
    return report


def select(requested: SolverBackend, capability: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve a requested backend. Explicit cuDSS fails closed, auto falls back to CPU."""
    requested = validate_backend(requested)
    if requested == "cpu":
        if capability is None:
            capability = {"ready": False, "runtime_probe": "skipped", "reason": "backend_not_requested"}
        return {"requested": requested, "selected": "cpu", "ready": True, "capability": capability}
    if capability is None:
        capability = inspect()
    if capability.get("ready"):
        return {"requested": requested, "selected": "cudss", "ready": True, "capability": capability}
    reason = "CUDA/cuDSS host prerequisites are unavailable"
    if requested == "cudss":
        return {
            "requested": requested, "selected": None, "ready": False,
            "reason": reason, "capability": capability,
        }
    return {
        "requested": requested, "selected": "cpu", "ready": True,
        "reason": reason, "capability": capability,
    }


if __name__ == "__main__":
    print(json.dumps(_native_probe(Path(sys.argv[1]), Path(sys.argv[2]))))
