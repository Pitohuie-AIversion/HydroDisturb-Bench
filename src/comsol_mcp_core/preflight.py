"""Host snapshots and optional short-lived license probes for COMSOL MCP work."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .compatibility import PROFILE_64, ComsolVersionProfile
from .java_bridge_base import java_temp_roots
from .memory_estimate import estimate_peak_memory
from .safety import ERR_INSUFFICIENT_RESOURCES, ERR_MCP_VERSION_MISMATCH, format_error


def version_block(
    preview: bool,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    server_identity_fn: Callable[[], dict[str, Any]],
    **extra: Any,
) -> dict[str, Any] | None:
    """Detect stale stdio sessions before license checkout."""
    server = server_identity_fn()
    if server["restart_required"] is not True:
        return None
    message = (
        f"MCP source changed. Reconnect {profile.mcp_mount_name}, "
        "refresh tools/list and repeat preflight."
    )
    data = {
        "mcp_server": server,
        "action": "reconnect_mcp",
        "preflight": {
            "ready": False,
            "blockers": [message],
            "warnings": [],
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
) -> None:
    for name, value in (
        ("min_free_disk_bytes", min_free_disk_bytes),
        ("min_available_memory_bytes", min_available_memory_bytes),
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
    license_check: str = "off",
    license_products: list[str] | None = None,
    process_runner: Any = None,
    profile: ComsolVersionProfile = PROFILE_64,
    available_memory_fn: Callable[[], int | None] | None = None,
    shutil_mod: Any = None,
    license_validate_fn: Callable[..., None] | None = None,
    license_probe_fn: Callable[..., dict[str, Any]] | None = None,
    java_temp_roots_fn: Callable[[Path | None], Any] | None = None,
) -> dict[str, Any]:
    """Check available resources without reserving capacity."""
    validate_limits(
        min_free_disk_bytes=min_free_disk_bytes,
        min_available_memory_bytes=min_available_memory_bytes,
    )
    mem_fn = _available_memory if available_memory_fn is None else available_memory_fn
    shutil_ref = shutil if shutil_mod is None else shutil_mod
    temp_roots_fn = java_temp_roots if java_temp_roots_fn is None else java_temp_roots_fn

    blockers: list[str] = []
    warnings: list[str] = []
    estimate = None
    memory_floor = min_available_memory_bytes or 0
    if not publish_only:
        if license_validate_fn is not None:
            license_validate_fn(source, license_check, license_products)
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
        paths.pop("job")
        min_available_memory_bytes = None
    else:
        try:
            memory = mem_fn()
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
            java_temp = next(temp_roots_fn(temp), None)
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
                free = shutil_ref.disk_usage(parent).free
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
    license_info: dict[str, Any] = {"mode": license_check, "outcome": "not_checked"}
    if publish_only:
        license_info["outcome"] = "not_required"
    elif license_check != "off":
        if blockers:
            license_info["outcome"] = "skipped_resource_block"
        elif license_probe_fn is not None:
            license_info = license_probe_fn(
                source, license_check, license_products, process_runner=process_runner
            )
            if "error_code" in license_info:
                blockers.append(f"COMSOL {profile.version} license check: {license_info['outcome']}")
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
    }


def failure_code(report: dict[str, Any]) -> str:
    return report.get("license", {}).get("error_code", ERR_INSUFFICIENT_RESOURCES)
