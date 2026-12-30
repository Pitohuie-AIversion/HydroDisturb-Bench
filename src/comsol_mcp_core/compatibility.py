"""Unified COMSOL version profiles, compatibility matrix loader, and checkpoint version gate."""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ModelValidationError

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MATRIX_PATH = _REPO_ROOT / "configs" / "compatibility_matrix.json"

_VERSION_RE = re.compile(r"\b([56]\.\d+)(?:\.(\d+)\.(\d+))?\b")
_FILEVERSION_RE = re.compile(r"^\s*(\d+)\s*:(.*)$")
_MODELINFO_VER_RE = re.compile(r'comsolVersion\s*=\s*"([^"]+)"')


@dataclass(frozen=True)
class ComsolVersionProfile:
    """Version-specific configuration and API compatibility rules for COMSOL MCP adapters."""

    version: str
    verified_builds: tuple[str, ...]
    fileversion: int
    package_name: str
    server_name: str
    cli_prog: str
    logger_name: str
    # Environment namespace
    root_env: str
    job_dir_env: str
    default_job_dir: str
    lock_dir_env: str
    launch_mode_env: str
    compiler_env: str | None
    java_heap_env: str
    batch_args_env: str
    np_env: str
    numasets_env: str
    numafirst_env: str
    lock_subdir: str
    solver_lock_name: str
    # Installation discovery
    registry_subkey: str
    windows_candidates: tuple[str, ...]
    posix_candidates: tuple[str, ...]
    user_prefs_subdir: str
    # Toolchain & Java compliance
    java_source_level: str
    javac_present: bool
    jdt_supported: bool
    jna_present: bool
    wildcard_classpath_supported: bool
    ext_native_dirs: tuple[str, ...]
    unsupported_jvm_flags: tuple[str, ...]
    # Bridge class names & marker prefixes
    bridge_class: str
    standalone_class: str
    universal_class: str
    log_prefix: str
    seed_prefix: str
    # API restrictions (empty for 6.4)
    unsupported_subsystems: frozenset[str] = field(default_factory=frozenset)
    unsupported_model_actions: frozenset[str] = field(default_factory=frozenset)
    unsupported_metadata_fields: frozenset[str] = field(default_factory=frozenset)
    unsupported_geom_export_type: bool = False
    unsupported_pair_props: frozenset[str] = field(default_factory=frozenset)
    unsupported_multiphysics_nested: bool = False
    unsupported_mesh_lock: bool = False
    unsupported_ode_field: bool = False
    unsupported_postprocess_actions: frozenset[str] = field(default_factory=frozenset)
    unsupported_report_templates: bool = False
    unsupported_view_clip: bool = False
    unsupported_inspect_categories: frozenset[str] = field(default_factory=frozenset)
    subsystem_count: int = 28

    @property
    def major(self) -> str:
        return self.version

    @property
    def license_marker(self) -> str:
        return f"{self.log_prefix}_LICENSE="

    @property
    def model_marker(self) -> str:
        return f"{self.log_prefix}_MODEL"

    @property
    def metric_marker(self) -> str:
        return f"{self.log_prefix}_METRIC="

    @property
    def checkpoint_times_marker(self) -> str:
        return f"{self.log_prefix}_CHECKPOINT_TIMES="

    @property
    def solver_dofs_marker(self) -> str:
        return f"{self.log_prefix}_SOLVER_DOFS="

    @property
    def bdf_restart_marker(self) -> str:
        return f"{self.log_prefix}_BDF_RESTART="

    @property
    def supports_java8_plus(self) -> bool:
        return self.java_source_level not in ("1.7", "7")

    @property
    def namespace(self) -> str:
        return {"5.5": "comsol55", "6.0": "comsol60"}.get(self.version, "hydrobench")

    @property
    def solver_prefs_env(self) -> str:
        return {"5.5": "COMSOL55_SOLVER_PREFS", "6.0": "COMSOL60_SOLVER_PREFS"}.get(
            self.version, "HYDROBENCH_SOLVER_PREFS"
        )

    @property
    def var_prefix(self) -> str:
        return {"5.5": "c55", "6.0": "c60"}.get(self.version, "hd")

    @property
    def java_marker_prefix(self) -> str:
        return {"5.5": "C55", "6.0": "C60"}.get(self.version, "HD")

    @property
    def solver_sequences_arg(self) -> str:
        return "All" if self.version == "6.4" else "SolverSequence"

    @property
    def replay_stop_tag(self) -> str:
        return f"{self.var_prefix}ReplayStop"

    @property
    def replay_stop_desc(self) -> str:
        return f"{self.log_prefix} checkpoint"

    @property
    def worker_module(self) -> str:
        return f"{self.package_name}.job_worker"

    @property
    def mcp_mount_name(self) -> str:
        return {"5.5": "comsol55_mcp", "6.0": "comsol60_mcp"}.get(self.version, "hydro_comsol")


PROFILE_55 = ComsolVersionProfile(
    version="5.5",
    verified_builds=("5.5.0.359",),
    fileversion=1406,
    package_name="comsol55_mcp",
    server_name="comsol-multiphysics-55",
    cli_prog="comsol55-mcp",
    logger_name="comsol55_mcp",
    root_env="COMSOL55_ROOT",
    job_dir_env="COMSOL55_MCP_JOB_DIR",
    default_job_dir="~/.comsol55_mcp/jobs",
    lock_dir_env="COMSOL55_MCP_LOCK_DIR",
    launch_mode_env="COMSOL55_MCP_LAUNCH_MODE",
    compiler_env="COMSOL55_MCP_COMPILER",
    java_heap_env="COMSOL55_MCP_JAVA_HEAP",
    batch_args_env="COMSOL55_MCP_BATCH_ARGS",
    np_env="COMSOL55_MCP_NP",
    numasets_env="COMSOL55_MCP_NUMASETS",
    numafirst_env="COMSOL55_MCP_NUMAFIRST",
    lock_subdir="comsol55_mcp_locks",
    solver_lock_name="comsol55_solver.lock",
    registry_subkey=r"SOFTWARE\COMSOL\COMSOL55",
    windows_candidates=(
        r"C:\Program Files\COMSOL\COMSOL55\Multiphysics",
        r"D:\Program Files\COMSOL\COMSOL55\Multiphysics",
        r"C:\COMSOL55\Multiphysics",
        r"D:\COMSOL55\Multiphysics",
    ),
    posix_candidates=(
        "/usr/local/comsol55/multiphysics",
        "/opt/comsol55/multiphysics",
    ),
    user_prefs_subdir="v55",
    java_source_level="1.7",
    javac_present=False,
    jdt_supported=True,
    jna_present=False,
    wildcard_classpath_supported=False,
    ext_native_dirs=(),
    unsupported_jvm_flags=("-XX:+UseAllWindowsProcessorGroups",),
    bridge_class="ComsolBridge55",
    standalone_class="ComsolStandalone55",
    universal_class="UniversalWorkflowBridge55",
    log_prefix="COMSOL55",
    seed_prefix="c55seed",
    unsupported_subsystems=frozenset({"thermodynamics", "external_interfaces"}),
    unsupported_model_actions=frozenset({"envmap"}),
    unsupported_metadata_fields=frozenset({"title", "description", "exclude_computed_data"}),
    unsupported_geom_export_type=True,
    unsupported_pair_props=frozenset(
        {
            "extTol",
            "compatibleMeshesTol",
            "contactSearchDist",
            "contactSearchTol",
            "contactSelectionType",
            "elementwise",
            "manualFrame",
            "excludeSource",
            "excludeDestination",
        }
    ),
    unsupported_multiphysics_nested=True,
    unsupported_mesh_lock=True,
    unsupported_ode_field=True,
    unsupported_postprocess_actions=frozenset({"color_table", "configuration"}),
    unsupported_report_templates=True,
    unsupported_view_clip=True,
    unsupported_inspect_categories=frozenset(
        {"envmap", "thermodynamics", "externalInterface", "colorTable", "configuration"}
    ),
    subsystem_count=26,
)

PROFILE_60 = ComsolVersionProfile(
    version="6.0",
    verified_builds=("6.0.0.318",),
    fileversion=1651,
    package_name="comsol60_mcp",
    server_name="comsol-multiphysics-60",
    cli_prog="comsol60-mcp",
    logger_name="comsol60_mcp",
    root_env="COMSOL60_ROOT",
    job_dir_env="COMSOL60_MCP_JOB_DIR",
    default_job_dir="~/.comsol60_mcp/jobs",
    lock_dir_env="COMSOL60_MCP_LOCK_DIR",
    launch_mode_env="COMSOL60_MCP_LAUNCH_MODE",
    compiler_env="COMSOL60_MCP_COMPILER",
    java_heap_env="COMSOL60_MCP_JAVA_HEAP",
    batch_args_env="COMSOL60_MCP_BATCH_ARGS",
    np_env="COMSOL60_MCP_NP",
    numasets_env="COMSOL60_MCP_NUMASETS",
    numafirst_env="COMSOL60_MCP_NUMAFIRST",
    lock_subdir="comsol60_mcp_locks",
    solver_lock_name="comsol60_solver.lock",
    registry_subkey=r"SOFTWARE\COMSOL\COMSOL60",
    windows_candidates=(
        r"C:\Program Files\COMSOL\COMSOL60\Multiphysics",
        r"D:\Program Files\COMSOL\COMSOL60\Multiphysics",
        r"C:\COMSOL60\Multiphysics",
        r"D:\COMSOL60\Multiphysics",
    ),
    posix_candidates=(
        "/usr/local/comsol60/multiphysics",
        "/opt/comsol60/multiphysics",
    ),
    user_prefs_subdir="v60",
    java_source_level="11",
    javac_present=True,
    jdt_supported=False,
    jna_present=True,
    wildcard_classpath_supported=False,
    ext_native_dirs=(
        "ext/cadimport/win64",
        "ext/dcm/win64",
        "ext/graphicsmagick/win64",
        "ext/sqlite/win64",
    ),
    unsupported_jvm_flags=("-XX:+UseAllWindowsProcessorGroups",),
    bridge_class="ComsolBridge60",
    standalone_class="ComsolStandalone60",
    universal_class="UniversalWorkflowBridge60",
    log_prefix="COMSOL60",
    seed_prefix="c60seed",
    unsupported_subsystems=frozenset(),
    unsupported_model_actions=frozenset({"envmap"}),
    unsupported_metadata_fields=frozenset(),
    unsupported_geom_export_type=True,
    unsupported_pair_props=frozenset(
        {
            "extTol",
            "compatibleMeshesTol",
            "contactSearchDist",
            "contactSearchTol",
            "contactSelectionType",
            "manualFrame",
            "excludeSource",
            "excludeDestination",
        }
    ),
    unsupported_multiphysics_nested=True,
    unsupported_mesh_lock=True,
    unsupported_ode_field=True,
    unsupported_postprocess_actions=frozenset({"color_table", "configuration"}),
    unsupported_report_templates=False,
    unsupported_view_clip=False,
    unsupported_inspect_categories=frozenset({"envmap", "colorTable", "configuration"}),
    subsystem_count=28,
)

PROFILE_64 = ComsolVersionProfile(
    version="6.4",
    verified_builds=("6.4.0.429", "6.4.0.293"),
    fileversion=2092,
    package_name="hydro_disturb_bench.mcp",
    server_name="comsol-multiphysics",
    cli_prog="comsol-mcp",
    logger_name="hydro_disturb_bench.mcp",
    root_env="COMSOL_ROOT",
    job_dir_env="HYDROBENCH_JOB_DIR",
    default_job_dir="~/.hydrodisturb/jobs",
    lock_dir_env="HYDROBENCH_COMSOL_LOCK_DIR",
    launch_mode_env="HYDROBENCH_COMSOL_LAUNCH_MODE",
    compiler_env=None,
    java_heap_env="HYDROBENCH_COMSOL_JAVA_HEAP",
    batch_args_env="HYDROBENCH_COMSOL_BATCH_ARGS",
    np_env="HYDROBENCH_COMSOL_NP",
    numasets_env="HYDROBENCH_COMSOL_NUMASETS",
    numafirst_env="HYDROBENCH_COMSOL_NUMAFIRST",
    lock_subdir="hydrobench_comsol_locks",
    solver_lock_name="comsol_solver.lock",
    registry_subkey=r"SOFTWARE\COMSOL\COMSOL64",
    windows_candidates=(
        r"C:\Program Files\COMSOL\COMSOL64\Multiphysics",
        r"C:\Program Files\COMSOL64\Multiphysics",
        r"C:\COMSOL64\Multiphysics",
    ),
    posix_candidates=(
        "/usr/local/comsol64/multiphysics",
        "/opt/comsol64/multiphysics",
    ),
    user_prefs_subdir="v64",
    java_source_level="21",
    javac_present=True,
    jdt_supported=False,
    jna_present=True,
    wildcard_classpath_supported=True,
    ext_native_dirs=(
        "ext/cadimport/win64",
        "ext/cuda/win64",
        "ext/cudss/win64",
        "ext/dcm/win64",
        "ext/graphicsmagick/win64",
        "ext/sqlite/win64",
    ),
    unsupported_jvm_flags=(),
    bridge_class="ComsolBridge",
    standalone_class="ComsolStandalone",
    universal_class="UniversalWorkflowBridge",
    log_prefix="HYDRO",
    seed_prefix="hdseed",
    unsupported_subsystems=frozenset(),
    unsupported_model_actions=frozenset(),
    unsupported_metadata_fields=frozenset(),
    unsupported_geom_export_type=False,
    unsupported_pair_props=frozenset(),
    unsupported_multiphysics_nested=False,
    unsupported_mesh_lock=False,
    unsupported_ode_field=False,
    unsupported_postprocess_actions=frozenset(),
    unsupported_report_templates=False,
    unsupported_view_clip=False,
    unsupported_inspect_categories=frozenset(),
    subsystem_count=28,
)

PROFILES: dict[str, ComsolVersionProfile] = {
    "5.5": PROFILE_55,
    "6.0": PROFILE_60,
    "6.4": PROFILE_64,
}


def get_profile(version: str) -> ComsolVersionProfile:
    """Return the canonical ``ComsolVersionProfile`` for ``'5.5'``, ``'6.0'``, or ``'6.4'``."""
    major, _ = parse_comsol_version(version)
    key = major or str(version).strip()
    if key not in PROFILES:
        raise ValueError(f"Unsupported COMSOL profile version {version!r}; expected 5.5, 6.0, or 6.4")
    return PROFILES[key]


def load_compatibility_matrix(path: Path | str | None = None) -> dict[str, Any]:
    """Load the unified ``configs/compatibility_matrix.json`` (or explicit path)."""
    target = Path(path) if path is not None else DEFAULT_MATRIX_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def parse_comsol_version(raw: str | None) -> tuple[str | None, str | None]:
    """Extract ``(major_minor, full_version)`` from a COMSOL version/build string."""
    if not raw or not isinstance(raw, str):
        return None, None
    text = raw.strip()
    m = _VERSION_RE.search(text)
    if not m:
        return None, None
    major_minor = m.group(1)
    full = m.group(0)
    return major_minor, full


def inspect_mph_version_metadata(mph_path: Path | str) -> dict[str, Any]:
    """Read-only probe of ``fileversion`` and ``modelinfo.xml`` inside a `.mph` ZIP archive.

    Returns ``comsol_version=None`` gracefully when *mph_path* is a synthetic
    non-ZIP fixture or omits version metadata.
    """
    p = Path(mph_path)
    result: dict[str, Any] = {
        "is_zip_mph": False,
        "comsol_version": None,
        "major_version": None,
        "fileversion": None,
        "fileversion_raw": None,
    }
    if not p.is_file():
        return result
    try:
        if not zipfile.is_zipfile(p):
            return result
        with zipfile.ZipFile(p, "r") as zf:
            result["is_zip_mph"] = True
            names = set(zf.namelist())
            if "fileversion" in names:
                fv_raw = zf.read("fileversion").decode("utf-8", errors="replace").strip()
                result["fileversion_raw"] = fv_raw
                m_fv = _FILEVERSION_RE.match(fv_raw)
                if m_fv:
                    result["fileversion"] = int(m_fv.group(1))
                    major, full = parse_comsol_version(m_fv.group(2))
                    if major:
                        result["major_version"] = major
                        result["comsol_version"] = full
            if "modelinfo.xml" in names:
                mi_head = zf.read("modelinfo.xml")[:2048].decode("utf-8", errors="replace")
                m_mi = _MODELINFO_VER_RE.search(mi_head)
                if m_mi:
                    major, full = parse_comsol_version(m_mi.group(1))
                    if full:
                        result["comsol_version"] = full
                    if major:
                        result["major_version"] = major
    except (OSError, zipfile.BadZipFile, ValueError):
        pass
    return result


def validate_checkpoint_version_compat(
    checkpoint_version: str | None,
    target_version: str,
    *,
    checkpoint_fileversion: int | None = None,
    target_fileversion: int | None = None,
) -> dict[str, Any]:
    """Enforce ``bdf_checkpoint_resume = same_major_only`` across COMSOL versions.

    - Cross-major-version resumes (e.g. ``5.5 <-> 6.0 <-> 6.4``) raise
      ``ModelValidationError`` immediately.
    - Same-major builds (e.g. ``6.4.0.429 <-> 6.4.0.293`` with
      ``fileversion == 2092``) are accepted.
    """
    tgt_major, tgt_full = parse_comsol_version(target_version)
    if not tgt_major:
        raise ModelValidationError(f"Unrecognized target COMSOL version: {target_version!r}")

    profile = PROFILES.get(tgt_major)
    expected_fv = target_fileversion if target_fileversion is not None else (
        profile.fileversion if profile else None
    )

    ckpt_major, ckpt_full = parse_comsol_version(checkpoint_version)
    if not ckpt_major and checkpoint_fileversion is None:
        return {
            "compatible": True,
            "reason": "checkpoint_version_unknown",
            "target_major": tgt_major,
            "target_version": tgt_full or tgt_major,
        }

    # Infer major from fileversion if version string absent
    if not ckpt_major and checkpoint_fileversion is not None:
        matrix = load_compatibility_matrix()
        fv_map = (matrix.get("cross_version_rules") or {}).get("same_major_fileversion_compat") or {
            "6.4": 2092,
            "6.0": 1651,
            "5.5": 1406,
        }
        for ver_key, fv_val in fv_map.items():
            if int(fv_val) == int(checkpoint_fileversion):
                ckpt_major = ver_key
                break

    if ckpt_major and ckpt_major != tgt_major:
        raise ModelValidationError(
            f"Cross-major-version BDF checkpoint resume is forbidden: checkpoint COMSOL "
            f"{ckpt_full or ckpt_major} cannot be resumed under target COMSOL {tgt_full or tgt_major} "
            f"(rule: same_major_only)."
        )

    if (
        checkpoint_fileversion is not None
        and expected_fv is not None
        and int(checkpoint_fileversion) != int(expected_fv)
    ):
        raise ModelValidationError(
            f"COMSOL fileversion mismatch ({checkpoint_fileversion} != {expected_fv}) "
            f"between checkpoint ({ckpt_full or ckpt_major}) and target ({tgt_full or tgt_major})."
        )

    return {
        "compatible": True,
        "checkpoint_major": ckpt_major or tgt_major,
        "checkpoint_version": ckpt_full or ckpt_major,
        "target_major": tgt_major,
        "target_version": tgt_full or tgt_major,
        "fileversion": checkpoint_fileversion if checkpoint_fileversion is not None else expected_fv,
    }


def check_model_version_compat(
    mph_path: Path | str,
    target_version: str,
    *,
    raise_on_mismatch: bool = True,
) -> dict[str, Any]:
    """Inspect a `.mph` file on disk and validate version compatibility against *target_version*."""
    meta = inspect_mph_version_metadata(mph_path)
    if meta["comsol_version"] is None and meta["fileversion"] is None:
        return {"compatible": True, **meta, "target_version": target_version}
    try:
        compat = validate_checkpoint_version_compat(
            meta["comsol_version"],
            target_version,
            checkpoint_fileversion=meta["fileversion"],
        )
        return {**meta, **compat}
    except ModelValidationError as exc:
        if raise_on_mismatch:
            raise
        return {
            **meta,
            "compatible": False,
            "error": str(exc),
            "target_version": target_version,
        }


__all__ = [
    "ComsolVersionProfile",
    "DEFAULT_MATRIX_PATH",
    "PROFILE_55",
    "PROFILE_60",
    "PROFILE_64",
    "PROFILES",
    "check_model_version_compat",
    "get_profile",
    "inspect_mph_version_metadata",
    "load_compatibility_matrix",
    "parse_comsol_version",
    "validate_checkpoint_version_compat",
]
