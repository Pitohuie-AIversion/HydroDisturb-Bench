"""Per-solve CPU settings and independent COMSOL progress evidence."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ComsolConnectionError, ModelValidationError
from .java_bridge_base import graphics_preference_seed_dir

KEY = "solver_cores"
MARKER = "HYDRO_SOLVER_CORES="
PROOF = "jvm_and_comsol_log"
_ENGLISH = re.compile(r"Using [1-9][0-9]* sockets? with ([1-9][0-9]{0,8}) cores? in total on .+")
_CHINESE = re.compile(
    r"在以下位置使用\s*[1-9][0-9]*\s*个插槽[：:]\s*.+?\s*上[（(]共\s*([1-9][0-9]{0,8})\s*个内核[）)][。.]?"
)


def marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_SOLVER_CORES="


def valid(n: object) -> bool:
    return type(n) is int and 0 < n < 1_000_000_000


def capacity() -> int | None:
    """Conservative logical CPU ceiling, not a count of idle physical cores."""
    count = getattr(os, "process_cpu_count", os.cpu_count)()
    try:
        if hasattr(os, "sched_getaffinity"):
            allowed = len(os.sched_getaffinity(0))
            count = min(count, allowed) if count is not None else allowed
    except OSError:
        return None
    return count


def verify_plan(job: dict) -> None:
    requested = job.get(KEY)
    if KEY in job and not valid(requested):
        raise ModelValidationError("Invalid solver_cores in saved job")
    limits = job.get("resource_limits", {})
    if (
        not isinstance(limits, dict)
        or (KEY in limits) != (KEY in job)
        or (KEY in limits and (not valid(limits[KEY]) or limits[KEY] != requested))
    ):
        raise ModelValidationError("Resource limits differ from the saved solver core count")
    for kind in ("plan", "checkpoints"):
        for row in job[kind]:
            if (KEY in row) != (KEY in job) or (
                KEY in row and (not valid(row[KEY]) or row[KEY] != requested)
            ):
                raise ModelValidationError("Solver core count differs from the saved job")
            if kind == "checkpoints" and (
                row.get("solver_cores_evidence") != (PROOF if KEY in job else None)
            ):
                raise ModelValidationError("Missing or unexpected solver core evidence")


def launch(
    cmd: list[str],
    cwd: Path,
    env: dict | None,
    count: int,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    seed_dir_fn: Callable[[Path], Path | None] | None = None,
) -> tuple[list[str], dict]:
    """Prepare only the dedicated solver JVM in its disposable Java work directory."""
    if not valid(count):
        raise ModelValidationError("Invalid requested solver core count")
    java = Path(cmd[0])
    if java.name.lower() not in ("java", "java.exe") or "DynamicSnippetExecutor" not in cmd:
        raise ModelValidationError("Explicit solver_cores requires a standalone solver JVM")
    prefs = cwd / "solver-preferences"
    prefs.mkdir()
    if sys.platform == "win32":
        seed_profile = (
            seed_dir_fn(java.parents[4])
            if seed_dir_fn is not None
            else graphics_preference_seed_dir(java.parents[4], profile)
        )
        if seed_profile is not None:
            for name in ("comsol.prefs", "comsolserver.prefs"):
                source = seed_profile / name
                if source.is_file():
                    (prefs / name).write_bytes(source.read_bytes())
    else:
        try:
            seed_profile = (
                seed_dir_fn(java.parents[4])
                if seed_dir_fn is not None
                else graphics_preference_seed_dir(java.parents[4], profile)
            )
        except ComsolConnectionError:
            seed_profile = None
        if seed_profile is not None:
            for name in ("comsol.prefs", "comsolserver.prefs"):
                source = seed_profile / name
                if source.is_file():
                    (prefs / name).write_bytes(source.read_bytes())
    child = dict(os.environ if env is None else env)
    child.update(
        {
            "OMP_NUM_THREADS": str(count),
            "MKL_NUM_THREADS": str(count),
            profile.solver_prefs_env: str(prefs),
        }
    )
    flags = [f"-XX:ActiveProcessorCount={count}", f"-Dcs.prefsdir={prefs}"]
    return [cmd[0], *flags, *cmd[1:]], child


def setup(stage: dict, *, profile: ComsolVersionProfile = PROFILE_64) -> str:
    if KEY not in stage:
        return ""
    count = stage[KEY]
    if not valid(count):
        raise ModelValidationError("Invalid solver core count in stage")
    cores_marker = marker(profile)
    prefs_env = profile.solver_prefs_env
    return f"""
    int hdCpuCount=Runtime.getRuntime().availableProcessors();
    String hdPrefs=System.getProperty("cs.prefsdir");
    if (hdCpuCount!={count})
        throw new IllegalStateException("Solver JVM core count mismatch: requested={count}, observed="+hdCpuCount);
    if (hdPrefs==null || !hdPrefs.equals(System.getenv("{prefs_env}"))
            || !"{count}".equals(System.getenv("OMP_NUM_THREADS"))
            || !"{count}".equals(System.getenv("MKL_NUM_THREADS")))
        throw new IllegalStateException("Solver processor or private preference settings differ from request");
    System.out.println("{cores_marker}"+hdCpuCount);
    """


def native_count(line: bytes) -> int | None:
    line = line.lstrip(b" \t\r")
    if not line.startswith((b"Using ", "在以下位置使用".encode())):
        return None
    text = line.decode("utf-8", "replace").strip()
    match = _ENGLISH.fullmatch(text) or _CHINESE.fullmatch(text)
    return int(match[1]) if match else None


def verify(
    requested: int | None,
    controls: str,
    observed: int | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> None:
    cores_marker = marker(profile)
    values = [s for s in controls.splitlines() if s.startswith(cores_marker)]
    if requested is None and not values:
        return
    matched = values == [f"{cores_marker}{requested}"]
    if not valid(requested) or not matched or observed != requested:
        raise ModelValidationError(
            f"Solver core evidence mismatch: requested={requested}, COMSOL={observed}, "
            f"matching JVM marker={matched}"
        )
