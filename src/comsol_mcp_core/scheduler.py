"""Global 4-slot NUMA scheduler, host resource guardrails, and Windows Breakaway launcher."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .cfd_guardrails import (
    DISK_HALT_GB,
    DISK_WARN_GB,
    MIN_RAM_GB,
    query_available_ram_bytes,
    resolve_drive_path,
)
from .compatibility import PROFILE_64, ComsolVersionProfile, get_profile
from .errors import ERR_INSUFFICIENT_RESOURCES, ComsolError
from .file_transactions import file_publish_lock, is_pid_alive

MAX_CONCURRENT_SLOTS = 4
THREADS_PER_SLOT = 16

SLOT_TOPOLOGY: tuple[dict[str, Any], ...] = (
    {"slot_id": "slot_0_a", "numa_node": 0, "threads": THREADS_PER_SLOT},
    {"slot_id": "slot_1_a", "numa_node": 1, "threads": THREADS_PER_SLOT},
    {"slot_id": "slot_0_b", "numa_node": 0, "threads": THREADS_PER_SLOT},
    {"slot_id": "slot_1_b", "numa_node": 1, "threads": THREADS_PER_SLOT},
)

CREATE_BREAKAWAY_FROM_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
_REAL_POPEN = subprocess.Popen

_FORBIDDEN_STANDALONE_ENV_SUFFIXES = ("_NP", "_NUMASETS", "_NUMAFIRST")


def scheduler_dir() -> Path:
    """Return the host-wide shared scheduler state directory."""
    env_dir = os.environ.get("COMSOL_MCP_SCHEDULER_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".comsol_mcp" / "scheduler").resolve()


def _slots_file(base_dir: Path | None = None) -> Path:
    return (base_dir or scheduler_dir()) / "slots.json"


def _lock_file(base_dir: Path | None = None) -> Path:
    return (base_dir or scheduler_dir()) / "scheduler.lock"


def _empty_slot_state(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "slot_id": spec["slot_id"],
        "numa_node": int(spec["numa_node"]),
        "threads": int(spec["threads"]),
        "occupied": False,
        "job_id": None,
        "pid": None,
        "comsol_version": None,
        "acquired_at": None,
        "started_at": None,
        "breakaway_verified": False,
        "lease_token": None,
    }


def _default_registry() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "max_slots": MAX_CONCURRENT_SLOTS,
        "threads_per_slot": THREADS_PER_SLOT,
        "slots": {spec["slot_id"]: _empty_slot_state(spec) for spec in SLOT_TOPOLOGY},
    }


def _read_registry(base_dir: Path) -> dict[str, Any]:
    path = _slots_file(base_dir)
    if not path.is_file():
        return _default_registry()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("slots"), dict):
            return _default_registry()
    except (OSError, json.JSONDecodeError):
        return _default_registry()

    reg = _default_registry()
    for spec in SLOT_TOPOLOGY:
        sid = spec["slot_id"]
        loaded = data["slots"].get(sid)
        if isinstance(loaded, dict):
            entry = _empty_slot_state(spec)
            entry.update(loaded)
            entry.update(
                {
                    "slot_id": sid,
                    "numa_node": int(loaded.get("numa_node", spec["numa_node"])),
                    "threads": int(loaded.get("threads", spec["threads"])),
                    "occupied": bool(loaded.get("occupied")),
                    "job_id": loaded.get("job_id"),
                    "pid": loaded.get("pid"),
                    "comsol_version": loaded.get("comsol_version"),
                    "acquired_at": loaded.get("acquired_at"),
                    "started_at": loaded.get("started_at", loaded.get("acquired_at")),
                    "breakaway_verified": bool(loaded.get("breakaway_verified", False)),
                    "lease_token": loaded.get("lease_token"),
                }
            )
            reg["slots"][sid] = entry
    return reg


def _write_registry(base_dir: Path, reg: dict[str, Any]) -> None:
    base_dir.mkdir(parents=True, exist_ok=True)
    target = _slots_file(base_dir)
    tmp = base_dir / f"slots.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(reg, fh, indent=2, allow_nan=False)
        fh.flush()
        os.fsync(fh.fileno())
    for retry in range(5):
        try:
            os.replace(tmp, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or retry == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.01 * 2**retry)


def _reap_dead_slots(reg: dict[str, Any]) -> list[str]:
    reaped: list[str] = []
    for spec in SLOT_TOPOLOGY:
        sid = spec["slot_id"]
        slot = reg["slots"][sid]
        if not slot.get("occupied"):
            continue
        pid = slot.get("pid")
        alive = isinstance(pid, int) and pid > 0 and is_pid_alive(pid)
        if not alive:
            reg["slots"][sid] = _empty_slot_state(spec)
            reaped.append(sid)
    return reaped


def check_host_guardrails(
    output_dir: Path | str | None = None,
    *,
    target_path: Path | str | None = None,
    min_ram_gb: float = MIN_RAM_GB,
    disk_warn_gb: float = DISK_WARN_GB,
    disk_halt_gb: float = DISK_HALT_GB,
) -> dict[str, Any]:
    """Enforce host-wide >= 30 GiB free RAM and >= 40 GiB free disk (warning < 80 GiB)."""
    if os.environ.get("COMSOL_MCP_HOST_GUARDRAILS", "").strip() == "0":
        return {
            "allowed": True,
            "status": "BYPASSED",
            "bypassed": True,
            "reason": "Host guardrails disabled via COMSOL_MCP_HOST_GUARDRAILS=0",
            "warnings": [],
        }

    anchor_src = output_dir if output_dir is not None else target_path
    resolved_drive = resolve_drive_path(None, output_model=anchor_src)
    probe = resolved_drive
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent

    blockers: list[str] = []
    warnings: list[str] = []

    avail_ram_bytes, total_ram_bytes = query_available_ram_bytes()
    ram_avail_gb = (avail_ram_bytes / (1024**3)) if avail_ram_bytes is not None else None
    if ram_avail_gb is None:
        blockers.append("Unable to measure free physical RAM")
    elif ram_avail_gb < min_ram_gb:
        blockers.append(
            f"Free physical RAM {ram_avail_gb:.2f} GB is below {min_ram_gb:.1f} GB minimum"
        )

    disk_free_gb: float | None = None
    disk_total_gb: float | None = None
    try:
        usage = shutil.disk_usage(probe)
        disk_free_gb = usage.free / (1024**3)
        disk_total_gb = usage.total / (1024**3)
        if disk_free_gb < disk_halt_gb:
            blockers.append(
                f"Free disk space on {resolved_drive} ({disk_free_gb:.2f} GB) is below "
                f"halt threshold ({disk_halt_gb:.1f} GB)"
            )
        elif disk_free_gb < disk_warn_gb:
            warnings.append(
                f"Free disk space on {resolved_drive} ({disk_free_gb:.2f} GB) is below "
                f"advisory alert threshold ({disk_warn_gb:.1f} GB)"
            )
    except OSError as exc:
        blockers.append(f"Failed to query disk usage for {resolved_drive}: {exc}")

    allowed = len(blockers) == 0
    status = "CRITICAL" if not allowed else ("WARNING" if warnings else "PASS")
    return {
        "allowed": allowed,
        "status": status,
        "bypassed": False,
        "reason": "; ".join(blockers) if blockers else (warnings[0] if warnings else None),
        "blockers": blockers,
        "warnings": warnings,
        "drive": str(resolved_drive),
        "ram": {
            "available_bytes": avail_ram_bytes,
            "total_bytes": total_ram_bytes,
            "available_gb": round(ram_avail_gb, 3) if ram_avail_gb is not None else None,
            "min_ram_gb": min_ram_gb,
        },
        "disk": {
            "drive": str(resolved_drive),
            "free_gb": round(disk_free_gb, 3) if disk_free_gb is not None else None,
            "total_gb": round(disk_total_gb, 3) if disk_total_gb is not None else None,
            "warn_gb": disk_warn_gb,
            "halt_gb": disk_halt_gb,
        },
    }


def _find_slot_for_job(job_id: str | None) -> dict[str, Any] | None:
    if not job_id:
        return None
    base_dir = scheduler_dir()
    if not _slots_file(base_dir).is_file():
        return None
    reg = _read_registry(base_dir)
    for slot in reg["slots"].values():
        if slot.get("occupied") and slot.get("job_id") == job_id:
            return dict(slot)
    return None


def get_numa_runtime_config(
    *,
    job_id: str | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    slot: dict[str, Any] | None = None,
    threads: int = THREADS_PER_SLOT,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build Mode A standalone JVM thread/NUMA runtime environment variables.

    Preserves ``KMP_AFFINITY=disabled`` on 5.5/6.0 and NEVER sets
    ``*_NP`` / ``*_NUMASETS`` / ``*_NUMAFIRST`` batch variables on standalone JVMs.
    """
    source_env = base_env if base_env is not None else os.environ
    t_str = str(int(threads))
    cfg: dict[str, str] = {
        "OMP_NUM_THREADS": t_str,
        "MKL_NUM_THREADS": t_str,
        "COMSOL_MCP_ACTIVE_PROCESSORS": t_str,
    }

    existing_jto = source_env.get("JAVA_TOOL_OPTIONS", "").strip()
    if "-XX:ActiveProcessorCount=" in existing_jto:
        cfg["JAVA_TOOL_OPTIONS"] = existing_jto
    elif existing_jto:
        cfg["JAVA_TOOL_OPTIONS"] = f"{existing_jto} -XX:ActiveProcessorCount={t_str}"
    else:
        cfg["JAVA_TOOL_OPTIONS"] = f"-XX:ActiveProcessorCount={t_str}"

    if profile.version in ("5.5", "6.0") or sys.platform == "win32":
        kmp_existing = source_env.get("KMP_AFFINITY", "").strip()
        cfg["KMP_AFFINITY"] = kmp_existing if kmp_existing else "disabled"

    active_slot = slot if slot is not None else _find_slot_for_job(job_id)
    if isinstance(active_slot, dict):
        if "numa_node" in active_slot and active_slot["numa_node"] is not None:
            cfg["COMSOL_MCP_NUMA_NODE"] = str(active_slot["numa_node"])
        if active_slot.get("slot_id"):
            cfg["COMSOL_MCP_SLOT_ID"] = str(active_slot["slot_id"])

    # Safety invariant: never emit comsolbatch NP/NUMA env vars into standalone JVM env
    for forbidden_key in (
        profile.np_env,
        profile.numasets_env,
        profile.numafirst_env,
        "COMSOL55_MCP_NP",
        "COMSOL60_MCP_NP",
        "HYDROBENCH_COMSOL_NP",
    ):
        cfg.pop(forbidden_key, None)

    return cfg


def get_comsolbatch_numa_flags(
    slot: dict[str, Any] | int | None = None,
    *,
    threads: int = THREADS_PER_SLOT,
) -> list[str]:
    """Return Mode B ``comsolbatch.exe`` NUMA pinning CLI flags for a slot or NUMA node."""
    if isinstance(slot, dict):
        numa_node = int(slot.get("numa_node", 0))
    elif slot is None:
        numa_node = 0
    else:
        numa_node = int(slot)

    if numa_node < 0:
        raise ValueError(f"numa_node must be >= 0, got {numa_node}")

    return [
        "-np",
        str(int(threads)),
        "-numasets",
        "1",
        "-numafirst",
        str(numa_node),
        "-mpmode",
        "throughput",
        "-alloc",
        "scalable",
        "-blas",
        "mkl",
    ]


def _win32_kernel32() -> tuple[Any, type[Any]]:
    """Return ``(kernel32, GroupAffinityStruct)`` with explicit Win64 argtypes/restypes."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _GroupAffinity(ctypes.Structure):
        _fields_ = [
            ("Mask", ctypes.c_size_t),
            ("Group", ctypes.c_uint16),
            ("Reserved", ctypes.c_uint16 * 3),
        ]

    kernel32.GetNumaHighestNodeNumber.argtypes = [ctypes.POINTER(wintypes.ULONG)]
    kernel32.GetNumaHighestNodeNumber.restype = wintypes.BOOL

    kernel32.GetNumaNodeProcessorMaskEx.argtypes = [
        ctypes.c_uint16,
        ctypes.POINTER(_GroupAffinity),
    ]
    kernel32.GetNumaNodeProcessorMaskEx.restype = wintypes.BOOL

    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    kernel32.GetCurrentThread.argtypes = []
    kernel32.GetCurrentThread.restype = wintypes.HANDLE

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE

    kernel32.GetProcessAffinityMask.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.GetProcessAffinityMask.restype = wintypes.BOOL

    kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    kernel32.SetProcessAffinityMask.restype = wintypes.BOOL

    kernel32.SetThreadGroupAffinity.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_GroupAffinity),
        ctypes.POINTER(_GroupAffinity),
    ]
    kernel32.SetThreadGroupAffinity.restype = wintypes.BOOL

    kernel32.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    kernel32.IsProcessInJob.restype = wintypes.BOOL

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    return kernel32, _GroupAffinity


def bind_process_numa_affinity(numa_node: int, *, pid: int | None = None) -> dict[str, Any]:
    """Best-effort OS processor/NUMA group affinity binding for the current or target process."""
    target_pid = os.getpid() if pid is None else int(pid)
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32, group_affinity_cls = _win32_kernel32()

            highest = wintypes.ULONG(0)
            if not kernel32.GetNumaHighestNodeNumber(ctypes.byref(highest)):
                return {"bound": False, "reason": "numa_query_failed", "numa_node": numa_node}
            if numa_node > highest.value:
                return {
                    "bound": False,
                    "reason": "single_numa_node_host",
                    "numa_node": numa_node,
                    "highest_numa_node": int(highest.value),
                }

            node_aff = group_affinity_cls()
            if not kernel32.GetNumaNodeProcessorMaskEx(
                ctypes.c_uint16(numa_node), ctypes.byref(node_aff)
            ):
                return {"bound": False, "reason": "node_mask_unavailable", "numa_node": numa_node}
            if node_aff.Mask == 0:
                return {"bound": False, "reason": "empty_node_mask", "numa_node": numa_node}

            is_self = target_pid == os.getpid()
            proc_handle = (
                kernel32.GetCurrentProcess()
                if is_self
                else kernel32.OpenProcess(0x0600, False, wintypes.DWORD(target_pid))
            )
            if not proc_handle:
                return {"bound": False, "reason": "open_process_failed", "numa_node": numa_node}
            try:
                prev_proc_mask = ctypes.c_size_t(0)
                prev_sys_mask = ctypes.c_size_t(0)
                has_prev = bool(
                    kernel32.GetProcessAffinityMask(
                        proc_handle, ctypes.byref(prev_proc_mask), ctypes.byref(prev_sys_mask)
                    )
                )
                target_mask = (
                    (node_aff.Mask & prev_sys_mask.value)
                    if (has_prev and prev_sys_mask.value and (node_aff.Mask & prev_sys_mask.value))
                    else node_aff.Mask
                )
                ok = bool(kernel32.SetProcessAffinityMask(proc_handle, ctypes.c_size_t(target_mask)))
                err_code = 0 if ok else ctypes.get_last_error()
                prev_group_info: dict[str, int] | None = None
                if not ok and is_self:
                    prev_group_aff = group_affinity_cls()
                    if kernel32.SetThreadGroupAffinity(
                        kernel32.GetCurrentThread(),
                        ctypes.byref(node_aff),
                        ctypes.byref(prev_group_aff),
                    ):
                        ok = True
                        err_code = 0
                        prev_group_info = {
                            "mask": int(prev_group_aff.Mask),
                            "group": int(prev_group_aff.Group),
                        }
                return {
                    "bound": ok,
                    "numa_node": numa_node,
                    "mask": int(target_mask if prev_group_info is None else node_aff.Mask),
                    "group": int(node_aff.Group),
                    "previous_mask": int(prev_proc_mask.value) if has_prev else None,
                    **(
                        {"previous_thread_group": prev_group_info}
                        if prev_group_info is not None
                        else {}
                    ),
                    **({} if ok else {"reason": f"set_affinity_error:{err_code}"}),
                }
            finally:
                if not is_self:
                    kernel32.CloseHandle(proc_handle)
        except Exception as exc:
            return {"bound": False, "reason": f"win32_error:{type(exc).__name__}", "numa_node": numa_node}

    if hasattr(os, "sched_setaffinity") and hasattr(os, "sched_getaffinity"):
        cpulist_path = Path(f"/sys/devices/system/node/node{numa_node}/cpulist")
        if not cpulist_path.is_file():
            return {"bound": False, "reason": "sysfs_numa_unavailable", "numa_node": numa_node}
        try:
            cpus: set[int] = set()
            for part in cpulist_path.read_text(encoding="ascii").strip().split(","):
                if "-" in part:
                    lo_s, hi_s = part.split("-", 1)
                    cpus.update(range(int(lo_s), int(hi_s) + 1))
                elif part:
                    cpus.add(int(part))
            if not cpus:
                return {"bound": False, "reason": "empty_node_cpulist", "numa_node": numa_node}
            prev = sorted(os.sched_getaffinity(target_pid))
            os.sched_setaffinity(target_pid, cpus)
            return {
                "bound": True,
                "numa_node": numa_node,
                "cpus": sorted(cpus),
                "previous_cpus": prev,
            }
        except OSError as exc:
            return {"bound": False, "reason": f"posix_error:{exc}", "numa_node": numa_node}

    return {"bound": False, "reason": "unsupported_platform", "numa_node": numa_node}


def _restore_process_affinity(slot: dict[str, Any]) -> None:
    aff = slot.get("affinity")
    if not isinstance(aff, dict) or not aff.get("bound"):
        return
    if slot.get("pid") != os.getpid():
        return
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32, group_affinity_cls = _win32_kernel32()
            prev_tg = aff.get("previous_thread_group")
            if isinstance(prev_tg, dict):
                restore_ga = group_affinity_cls(
                    Mask=int(prev_tg["mask"]),
                    Group=int(prev_tg["group"]),
                )
                kernel32.SetThreadGroupAffinity(
                    kernel32.GetCurrentThread(),
                    ctypes.byref(restore_ga),
                    None,
                )
            elif aff.get("previous_mask"):
                kernel32.SetProcessAffinityMask(
                    kernel32.GetCurrentProcess(), ctypes.c_size_t(int(aff["previous_mask"]))
                )
        except Exception:
            pass
    elif hasattr(os, "sched_setaffinity") and aff.get("previous_cpus"):
        try:
            os.sched_setaffinity(0, set(aff["previous_cpus"]))
        except OSError:
            pass


def _resolve_profile_for_version(
    version: str | None,
    profile: ComsolVersionProfile | None = None,
) -> ComsolVersionProfile:
    if profile is not None:
        return profile
    if version:
        try:
            return get_profile(version)
        except ValueError:
            pass
    return PROFILE_64


def acquire_slot(
    *,
    job_id: str,
    job: dict[str, Any] | None = None,
    pid: int | None = None,
    bind_affinity: bool = True,
    comsol_version: str | None = None,
    profile: ComsolVersionProfile | None = None,
    wait: bool = False,
    wait_timeout_sec: float = 3600.0,
    poll_interval_sec: float = 0.5,
    check_fn: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Acquire one of the 4 global host NUMA solver slots, reaping dead leases first."""
    base_dir = scheduler_dir()
    owner_pid = os.getpid() if pid is None else int(pid)
    version = comsol_version or (
        str(job.get("comsol_major_version"))
        if isinstance(job, dict) and job.get("comsol_major_version")
        else None
    )
    eff_profile = _resolve_profile_for_version(version, profile)
    deadline = (time.monotonic() + float(wait_timeout_sec)) if wait else None

    acquired: dict[str, Any] | None = None
    while acquired is None:
        if check_fn is not None:
            check_fn()

        with file_publish_lock(_lock_file(base_dir), timeout_sec=10.0):
            reg = _read_registry(base_dir)
            reaped = _reap_dead_slots(reg)

            # Reuse existing live slot if the same job_id already holds one
            for spec in SLOT_TOPOLOGY:
                sid = spec["slot_id"]
                existing = reg["slots"][sid]
                if existing.get("occupied") and existing.get("job_id") == job_id:
                    now = time.time()
                    existing["pid"] = owner_pid
                    existing["acquired_at"] = now
                    if existing.get("started_at") is None:
                        existing["started_at"] = now
                    if version is not None:
                        existing["comsol_version"] = version
                    _write_registry(base_dir, reg)
                    acquired = dict(existing)
                    acquired["reaped_slots"] = reaped
                    break
            else:
                node_load = {0: 0, 1: 0}
                free_by_node: dict[int, list[dict[str, Any]]] = {0: [], 1: []}
                for spec in SLOT_TOPOLOGY:
                    sid = spec["slot_id"]
                    slot_entry = reg["slots"][sid]
                    node = int(spec["numa_node"])
                    if slot_entry.get("occupied"):
                        node_load[node] = node_load.get(node, 0) + 1
                    else:
                        free_by_node.setdefault(node, []).append(spec)

                candidates = [
                    (node_load.get(node, 0), node, specs[0])
                    for node, specs in free_by_node.items()
                    if specs
                ]
                if candidates:
                    candidates.sort(key=lambda item: (item[0], item[1]))
                    chosen_spec = candidates[0][2]
                    sid = chosen_spec["slot_id"]
                    lease_token = uuid.uuid4().hex
                    now = time.time()
                    breakaway_verified = (
                        bool(job.get("breakaway_verified", False))
                        if isinstance(job, dict) and "breakaway_verified" in job
                        else (_is_process_in_job(owner_pid) is False if sys.platform == "win32" else False)
                    )
                    record = {
                        "slot_id": sid,
                        "numa_node": int(chosen_spec["numa_node"]),
                        "threads": int(chosen_spec["threads"]),
                        "occupied": True,
                        "job_id": job_id,
                        "pid": owner_pid,
                        "comsol_version": version,
                        "acquired_at": now,
                        "started_at": now,
                        "breakaway_verified": breakaway_verified,
                        "lease_token": lease_token,
                    }
                    reg["slots"][sid] = record
                    _write_registry(base_dir, reg)
                    acquired = dict(record)
                    acquired["reaped_slots"] = reaped
                else:
                    if reaped:
                        _write_registry(base_dir, reg)
                    if not wait:
                        raise ComsolError(
                            ERR_INSUFFICIENT_RESOURCES,
                            "SLOTS_FULL: All 4 global NUMA solver slots are currently occupied",
                            details=json.dumps({"slots": reg["slots"]}),
                        )

        if acquired is None:
            assert deadline is not None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ComsolError(
                    ERR_INSUFFICIENT_RESOURCES,
                    f"SLOTS_FULL: Timed out after {wait_timeout_sec:.1f}s waiting for a free NUMA solver slot",
                    details=json.dumps({"job_id": job_id}),
                )
            time.sleep(min(max(0.01, float(poll_interval_sec)), remaining))

    if bind_affinity:
        acquired["affinity"] = bind_process_numa_affinity(
            int(acquired["numa_node"]), pid=owner_pid
        )
    else:
        acquired["affinity"] = {"bound": False, "reason": "disabled"}

    acquired["runtime_env"] = get_numa_runtime_config(
        job_id=job_id,
        profile=eff_profile,
        slot=acquired,
    )
    return acquired


def release_slot(slot: dict[str, Any] | str | None) -> bool:
    """Release a previously acquired NUMA solver slot."""
    if slot is None:
        return False

    if isinstance(slot, dict):
        _restore_process_affinity(slot)
        target_sid = slot.get("slot_id")
        target_job_id = slot.get("job_id")
        target_token = slot.get("lease_token")
    else:
        target_sid = str(slot)
        target_job_id = None
        target_token = None

    base_dir = scheduler_dir()
    if not _slots_file(base_dir).is_file():
        return False

    with file_publish_lock(_lock_file(base_dir), timeout_sec=10.0):
        reg = _read_registry(base_dir)
        released = False
        for spec in SLOT_TOPOLOGY:
            sid = spec["slot_id"]
            entry = reg["slots"][sid]
            if not entry.get("occupied"):
                continue
            sid_match = target_sid is not None and sid == target_sid
            job_match = target_sid is None and target_job_id is not None and entry.get("job_id") == target_job_id
            if sid_match or job_match:
                if target_token and entry.get("lease_token") and entry["lease_token"] != target_token:
                    continue
                reg["slots"][sid] = _empty_slot_state(spec)
                released = True
                break
        if released:
            _write_registry(base_dir, reg)
        return released


def get_scheduler_status(*, reap_dead: bool = True) -> dict[str, Any]:
    """Return host-wide 4-slot occupancy summary, optionally reaping dead PIDs."""
    base_dir = scheduler_dir()
    reaped: list[str] = []
    if reap_dead:
        with file_publish_lock(_lock_file(base_dir), timeout_sec=10.0):
            reg = _read_registry(base_dir)
            reaped = _reap_dead_slots(reg)
            if reaped:
                _write_registry(base_dir, reg)
    else:
        reg = _read_registry(base_dir)

    ordered_slots = [dict(reg["slots"][spec["slot_id"]]) for spec in SLOT_TOPOLOGY]
    occupied_count = sum(1 for s in ordered_slots if s.get("occupied"))
    return {
        "scheduler_dir": str(base_dir),
        "max_slots": MAX_CONCURRENT_SLOTS,
        "threads_per_slot": THREADS_PER_SLOT,
        "occupied_slots": occupied_count,
        "free_slots": MAX_CONCURRENT_SLOTS - occupied_count,
        "reaped_slots": reaped,
        "slots": ordered_slots,
    }


def _is_process_in_job(pid: int) -> bool | None:
    """Return True if *pid* is inside a Windows Job Object, False if broken away, else None."""
    if sys.platform != "win32" or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32, _ = _win32_kernel32()
        process_query_limited = 0x1000
        handle = kernel32.OpenProcess(wintypes.DWORD(process_query_limited), False, wintypes.DWORD(pid))
        if not handle:
            return None
        try:
            in_job = wintypes.BOOL(0)
            if kernel32.IsProcessInJob(handle, None, ctypes.byref(in_job)):
                return bool(in_job.value)
            return None
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


class _WmiProcessHandle:
    """Minimal Popen-compatible handle for processes spawned via WMI Win32_Process.Create."""

    def __init__(self, pid: int, *, breakaway_verified: bool = True) -> None:
        self.pid = int(pid)
        self.returncode: int | None = None
        self.breakaway_verified = breakaway_verified

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        if not is_pid_alive(self.pid):
            self.returncode = 0
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else (time.monotonic() + timeout)
        while is_pid_alive(self.pid):
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("wmi_process", timeout or 0.0)
            time.sleep(0.05)
        self.returncode = 0
        return 0


def _resolve_log_path(stdout: Any, log_path: Path | str | None = None) -> str | None:
    if log_path is not None and str(log_path).strip():
        return str(Path(log_path))
    name = getattr(stdout, "name", None)
    if isinstance(name, (str, os.PathLike)):
        text = str(name)
        if text and text != os.devnull:
            return text
    return None


def _build_wmi_startup_spec(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    log_path: Path | str | None = None,
) -> dict[str, Any]:
    """Construct WMI ``Win32_Process.Create`` command line, env array, and UTF-16LE PowerShell script."""
    import base64

    base_cmd = subprocess.list2cmdline(cmd)
    resolved_log = _resolve_log_path(None, log_path)
    if resolved_log is not None:
        cmd_line = f'cmd.exe /d /s /c "{base_cmd} >> "{resolved_log}" 2>&1"'
    else:
        cmd_line = base_cmd

    env_vars: list[str] = []
    if env is not None:
        for k, v in env.items():
            k_str = str(k)
            v_str = str(v)
            if not k_str or "=" in k_str or "\x00" in k_str or "\x00" in v_str:
                continue
            env_vars.append(f"{k_str}={v_str}")

    ps_script = (
        "$ErrorActionPreference = 'Stop'\n"
        "$raw = [Console]::In.ReadToEnd()\n"
        "$spec = $raw | ConvertFrom-Json\n"
        "$startup = ([wmiclass]'Win32_ProcessStartup').CreateInstance()\n"
        "$startup.ShowWindow = 0\n"
        "if ($null -ne $spec.env) {\n"
        "  $envList = @($spec.env | ForEach-Object { [string]$_ })\n"
        "  if ($envList.Count -gt 0) { $startup.EnvironmentVariables = [string[]]$envList }\n"
        "}\n"
        "$wmi = [wmiclass]'Win32_Process'\n"
        "$cwdArg = if ($spec.cwd) { [string]$spec.cwd } else { $null }\n"
        "$res = $wmi.Create([string]$spec.cmd, $cwdArg, $startup)\n"
        "if ($res.ReturnValue -eq 0 -and $res.ProcessId) {\n"
        "  Write-Output $res.ProcessId\n"
        "} else {\n"
        "  exit 1\n"
        "}\n"
    )
    encoded_ps = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    payload = {"cmd": cmd_line, "cwd": cwd, "env": env_vars}
    return {
        "cmd_line": cmd_line,
        "cwd": cwd,
        "log_path": resolved_log,
        "env_vars": env_vars,
        "encoded_command": encoded_ps,
        "stdin_json": json.dumps(payload, ensure_ascii=False),
    }


def _launch_via_wmi(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    log_path: Path | str | None = None,
) -> int | None:
    """Spawn a process via WMI ``Win32_Process.Create`` preserving env and log redirection."""
    if sys.platform != "win32":
        return None
    spec = _build_wmi_startup_spec(cmd, env=env, cwd=cwd, log_path=log_path)
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", spec["encoded_command"]],
            input=spec["stdin_json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip().isdigit():
            return int(res.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def launch_decoupled_worker(
    cmd: list[str],
    *,
    env: dict[str, str],
    stdout: Any,
    stderr: Any,
    popen_fn: Callable[..., Any] | None = None,
    cwd: str | None = None,
    log_path: Path | str | None = None,
    verify_breakaway: bool | None = None,
) -> Any:
    """Launch a job worker decoupled from IDE Windows Job Objects while preserving Popen mock seams."""
    actual_popen = subprocess.Popen if popen_fn is None else popen_fn
    is_mocked = actual_popen is not _REAL_POPEN
    do_verify = (not is_mocked) if verify_breakaway is None else bool(verify_breakaway)

    if os.name != "nt":
        proc = actual_popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        return proc

    breakaway_flags = CREATE_BREAKAWAY_FROM_JOB | CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    if not do_verify:
        return actual_popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            env=env,
            creationflags=breakaway_flags,
        )

    resolved_log = _resolve_log_path(stdout, log_path)
    proc: Any = None
    try:
        proc = actual_popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            env=env,
            cwd=cwd,
            creationflags=breakaway_flags,
        )
    except PermissionError:
        proc = None

    if proc is not None:
        pid = getattr(proc, "pid", None)
        in_job = _is_process_in_job(pid) if isinstance(pid, int) else None
        if in_job is False:
            try:
                setattr(proc, "breakaway_verified", True)
            except AttributeError:
                pass
            return proc
        if in_job is True:
            wmi_pid = _launch_via_wmi(cmd, env=env, cwd=cwd, log_path=resolved_log)
            if wmi_pid is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
                wmi_in_job = _is_process_in_job(wmi_pid)
                return _WmiProcessHandle(wmi_pid, breakaway_verified=(wmi_in_job is False))
        try:
            setattr(proc, "breakaway_verified", in_job is False)
        except AttributeError:
            pass
        return proc

    wmi_pid = _launch_via_wmi(cmd, env=env, cwd=cwd, log_path=resolved_log)
    if wmi_pid is not None:
        wmi_in_job = _is_process_in_job(wmi_pid)
        return _WmiProcessHandle(wmi_pid, breakaway_verified=(wmi_in_job is False))

    fallback_flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    proc = actual_popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        env=env,
        cwd=cwd,
        creationflags=fallback_flags,
    )
    pid = getattr(proc, "pid", None)
    in_job = _is_process_in_job(pid) if isinstance(pid, int) else None
    try:
        setattr(proc, "breakaway_verified", in_job is False)
    except AttributeError:
        pass
    return proc


__all__ = [
    "CREATE_BREAKAWAY_FROM_JOB",
    "CREATE_NEW_PROCESS_GROUP",
    "DETACHED_PROCESS",
    "MAX_CONCURRENT_SLOTS",
    "SLOT_TOPOLOGY",
    "THREADS_PER_SLOT",
    "acquire_slot",
    "bind_process_numa_affinity",
    "check_host_guardrails",
    "get_comsolbatch_numa_flags",
    "get_numa_runtime_config",
    "get_scheduler_status",
    "launch_decoupled_worker",
    "release_slot",
    "scheduler_dir",
]
