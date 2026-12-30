"""Host snapshots and optional short-lived license probes for COMSOL work."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..comsol_java.bridge import java_temp_roots
from . import cudss_options, gpu, gpu_memory, identity, license_probe
from . import solver_cores as core_control
from .license_probe import LicenseMode
from .memory_estimate import estimate_peak_memory
from .safety import ERR_INSUFFICIENT_RESOURCES, ERR_MCP_VERSION_MISMATCH, format_error


def version_block(preview: bool, **extra: Any) -> dict[str, Any] | None:
    """Detect stale stdio sessions before license checkout."""
    server = identity.server_identity()
    if server["restart_required"] is not True:
        return None
    message = "MCP source changed. Reconnect hydro_comsol, refresh tools/list and repeat preflight."
    data = {
        "mcp_server": server,
        "action": "reconnect_mcp",
        "preflight": {
            "ready": False, "blockers": [message], "warnings": [],
            "license": {"outcome": "not_checked"},
        },
        **extra,
    }
    if preview:
        return {"preflight_only": True, **data}
    return format_error(ERR_MCP_VERSION_MISMATCH, message, extra=data)


def validate_limits(
    *,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    min_free_gpu_memory_bytes: int | None = None,
) -> None:
    for name, value in (
        ("min_free_disk_bytes", min_free_disk_bytes),
        ("min_available_memory_bytes", min_available_memory_bytes),
        ("min_free_gpu_memory_bytes", min_free_gpu_memory_bytes),
    ):
        if value is not None and (type(value) is not int or not 0 <= value < 2**63):
            raise ValueError(f"{name} must be a nonnegative signed 64-bit integer")


def _available_memory() -> int | None:
    """Physical memory available now, excluding swap and virtual address space."""
    if os.name == "nt":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32),
                ("load", ctypes.c_uint32),
                ("total_phys", ctypes.c_uint64),
                ("avail_phys", ctypes.c_uint64),
                ("remaining_fields", ctypes.c_uint64 * 5),
            ]

        query = ctypes.WinDLL("kernel32").GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(MemoryStatus)]
        query.restype = ctypes.c_int
        info = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
        if query(ctypes.byref(info)) and info.avail_phys <= info.total_phys:
            return info.avail_phys
    elif sys.platform.startswith("linux"):
        with Path("/proc/meminfo").open(encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemAvailable:"):
                    _, amount, unit = line.split()
                    if unit == "kB" and amount.isdecimal():
                        return int(amount) * 1024
    return None


def _temp_path() -> Path:
    # tempfile.gettempdir() writes a probe file on first use. Mirror candidate order
    # using only metadata so the standalone resource query has no file side effects.
    if tempfile.tempdir is not None:
        return Path(os.fsdecode(tempfile.tempdir))
    candidates = [os.getenv(key) for key in ("TMPDIR", "TEMP", "TMP")]
    if os.name == "nt":
        candidates.extend(
            [
                os.path.expanduser(r"~\AppData\Local\Temp"),
                os.path.expandvars(r"%SYSTEMROOT%\Temp"),
                r"C:\temp",
                r"C:\tmp",
                r"\temp",
                r"\tmp",
            ]
        )
    else:
        candidates.extend(["/tmp", "/var/tmp", "/usr/tmp"])
    for name in candidates:
        if name and os.path.isdir(name) and os.access(name, os.W_OK | os.X_OK):
            return Path(name)
    return Path.cwd()


def _probe_directory(path: Path, *, allow_missing: bool) -> tuple[Path, int | str]:
    """Determine which filesystem would host a path without creating it."""
    current = path
    while True:
        try:
            meta = current.stat()
            break
        except FileNotFoundError:
            if not allow_missing or current == current.parent or current.is_symlink():
                raise
            current = current.parent
    if not stat.S_ISDIR(meta.st_mode):
        raise NotADirectoryError(current)
    if not os.access(current, os.W_OK | os.X_OK):
        raise PermissionError(current)
    # Older Windows Python versions can report st_dev == 0 on unrelated drives.
    return current, meta.st_dev or current.resolve().anchor.casefold()


def check_resources(
    source: Path | None,
    output: Path | None,
    job_root: Path | None,
    *,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    publish_only: bool = False,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
    solver_backend: gpu.SolverBackend = "cpu",
    solver_cores: int | None = None,
    gpu_options: dict[str, Any] | None = None,
    min_free_gpu_memory_bytes: int | None = None,
    gpu_memory_profile: dict[str, Any] | None = None,
    process_runner=None,
) -> dict[str, Any]:
    """Check available resources without reserving capacity.

    The disk floor is one input file per distinct volume. It is a minimal guard,
    not an estimate of mesh, solver, final MPH or checkpoint storage requirements.
    An explicit positive minimum requires an actual measurement.
    """
    validate_limits(
        min_free_disk_bytes=min_free_disk_bytes,
        min_available_memory_bytes=min_available_memory_bytes,
        min_free_gpu_memory_bytes=min_free_gpu_memory_bytes,
    )
    gpu.validate_backend(solver_backend)
    blockers: list[str] = []
    warnings: list[str] = []
    solver_info = {}
    if solver_cores is not None:
        if not core_control.valid(solver_cores):
            raise ValueError("solver_cores must be a positive integer below 1000000000")
        solver_info["solver_cores"] = solver_cores
        if not publish_only:
            available = core_control.capacity()
            solver_info["available_logical_cpus"] = available
            if available is None or solver_cores > available:
                blockers.append(f"solver_cores={solver_cores} exceeds known logical CPU capacity ({available})")
    estimate = None
    memory_floor = min_available_memory_bytes or 0
    gpu_floor = None
    gpu_estimate = None
    if not publish_only and solver_backend != "cpu":
        gpu_floor = min_free_gpu_memory_bytes or 0
        if gpu_memory_profile is not None:
            gpu_estimate = gpu_memory.estimate(gpu_memory_profile)
            warnings.extend(f"GPU: {w}" for w in gpu_estimate["warnings"])
            gpu_floor = max(gpu_floor, gpu_estimate["recommended_available_bytes"])
    backend = (
        {"selected": solver_backend, "ready": True,
         "capability": {"ready": False, "runtime_probe": "skipped", "reason": "publish_only"}}
        if publish_only else gpu.select(solver_backend)
    )
    if gpu_options is not None:
        solver_info[cudss_options.KEY] = cudss_options.normalize(gpu_options, solver_backend)
        if not publish_only:
            cudss_options.check_devices(backend, solver_info[cudss_options.KEY], gpu_floor)
    if gpu_floor:
        gpu_memory.apply_limit(backend, gpu_floor)
    if not backend["ready"]:
        blockers.append(str(backend.get("reason", "Requested solver backend is unavailable")))
    elif backend.get("reason"):
        warnings.append(f"solver_backend_auto_fallback:{backend['reason']}")
    if not publish_only:
        license_probe.validate_request(source, license_check, license_products)
        if memory_profile is not None:
            estimate = estimate_peak_memory(memory_profile)
            warnings.extend(estimate["warnings"])
            memory_floor = max(memory_floor, estimate["recommended_available_bytes"])
    size = None
    if source is not None:
        try:
            meta = source.stat()
            if not stat.S_ISREG(meta.st_mode):
                raise OSError("Not a regular file")
            size = meta.st_size
        except (OSError, ValueError):
            blockers.append("Source file missing or inaccessible")

    memory = None
    paths = {"job": job_root, "output": output.parent if output is not None else None}
    if publish_only:
        # The last checkpoint only needs a staged copy on the output volume.
        paths.pop("job")
        min_available_memory_bytes = None
    else:
        try:
            memory = _available_memory()
        except (OSError, ValueError, AttributeError):
            pass
        if memory is None:
            (blockers if memory_floor else warnings).append("Available physical memory unknown")
        elif memory < memory_floor:
            blockers.append(f"Available memory {memory} bytes below {memory_floor}")
        elif memory < (size or 0):
            warnings.append("Available physical memory is smaller than the input file")
        try:
            temp = _temp_path().absolute()
            paths["temp"] = temp
            java_temp = next(java_temp_roots(temp), None)
            if java_temp is None:
                blockers.append("No writable ASCII temporary directory for the Windows JVM")
            elif java_temp != temp:
                paths["java_temp"] = java_temp
        except (OSError, ValueError):
            blockers.append("Cannot locate the temporary directory")
    floor = max(1, size or 0, min_free_disk_bytes or 0)
    volumes: dict[int | str, dict[str, Any]] = {}
    for role, path in paths.items():
        if path is None:
            continue
        try:
            parent, device = _probe_directory(
                path.absolute(), allow_missing=role in ("job", "output")
            )
        except (OSError, ValueError, RuntimeError) as exc:
            blockers.append(f"Cannot use {role} directory ({type(exc).__name__})")
            continue
        if device not in volumes:
            try:
                free = shutil.disk_usage(parent).free
            except (OSError, ValueError):
                free = None
            volumes[device] = {
                "paths": {},
                "free_bytes": free,
                "required_bytes": floor,
                "min_free_disk_bytes": min_free_disk_bytes,
            }
        volumes[device]["paths"][role] = str(path)
    for volume in volumes.values():
        roles = ", ".join(volume["paths"])
        free = volume["free_bytes"]
        if free is None:
            (blockers if min_free_disk_bytes else warnings).append(
                f"Free space unknown for {roles}"
            )
        elif free < floor:
            blockers.append(f"Free space for {roles} is {free} bytes, below {floor}")
    license_info = {"mode": license_check, "outcome": "not_checked"}
    if publish_only:
        license_info["outcome"] = "not_required"
    elif license_check != "off":
        if blockers:
            license_info["outcome"] = "skipped_resource_block"
        else:
            license_info = license_probe.probe(
                source, license_check, license_products, process_runner=process_runner
            )
            if "error_code" in license_info:
                blockers.append(f"COMSOL license check: {license_info['outcome']}")
            elif license_check == "entitlement":
                warnings.append("Product coverage only. No seat availability check was requested.")
            else:
                warnings.append("Test checkout ended. No license is reserved for a future solve.")
    return {
        "ready": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "source_bytes": size,
        "available_memory_bytes": memory,
        "memory_estimate": estimate,
        "required_memory_bytes": None if publish_only else memory_floor,
        "license": license_info,
        "min_available_memory_bytes": min_available_memory_bytes,
        "min_free_disk_bytes": min_free_disk_bytes,
        "volumes": list(volumes.values()),
        "gpu_capability": backend["capability"],
        "gpu_memory_estimate": gpu_estimate,
        "required_gpu_memory_bytes": gpu_floor,
        "min_free_gpu_memory_bytes": min_free_gpu_memory_bytes,
        "solver_backend": solver_backend,
        **solver_info,
        "solver_backend_selected": backend.get("selected"),
        "solver_backend_reason": backend.get("reason"),
    }


def failure_code(report: dict[str, Any]) -> str:
    return report.get("license", {}).get("error_code", ERR_INSUFFICIENT_RESOURCES)
