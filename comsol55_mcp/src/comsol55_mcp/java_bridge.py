"""COMSOL 5.5 Java bridge adapter delegating to comsol_mcp_core.java_bridge_base."""

from __future__ import annotations

import os
import subprocess
import sys as sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import comsol_mcp_core.java_bridge_base as _base
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
from comsol_mcp_core.errors import (
    ERR_API_UNSUPPORTED,
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_INVALID_PARAMETER,
    ERR_INVALID_UNIT,
    ERR_MODEL_NOT_FOUND,
    ERR_MODEL_VALIDATION_FAILED,
    ERR_NODE_NOT_FOUND,
    ERR_SOLVER_FAILED,
    ApiUnsupportedError,
    ComsolConnectionError,
    ComsolError,
    InvalidParameterError,
    InvalidUnitError,
    ModelNotFoundError,
    ModelValidationError,
    NodeNotFoundError,
    SolverFailedError,
    map_error,
)
from comsol_mcp_core.file_transactions import (
    _atomic_publish_new_file,
    _is_file_locked,
    _posix_rename_noreplace,
    _safe_quarantine_move,
    _safe_quarantine_move_dir,
    compute_file_hash,
    file_publish_lock,
    is_pid_alive,
    is_task_active,
    list_quarantine_records,
    publish_staging_file,
    publish_staging_group,
    quarantine_staging_dir,
    quarantine_staging_file,
    recover_unclaimed_staging,
    task_staging_session,
)

GRAPHICS_COMMANDS = _base.GRAPHICS_COMMANDS
STANDALONE_COMMANDS = _base.STANDALONE_COMMANDS
UNIVERSAL_COMMANDS = _base.UNIVERSAL_COMMANDS

_JAVA_DIR = Path(__file__).resolve().parent / "java"
_CLASS_CACHE: dict[Path, Path] = {}

UNIVERSAL_CLASS_NAMES = (
    "ComsolBridge55.java",
    "ComsolStandalone55.java",
    "UniversalWorkflowBridge55.java",
)


def _is_comsol55_root(path: Path) -> bool:
    return _base.is_comsol_root_for_profile(path, _PROFILE)


def find_comsol55_root() -> Path:
    return _base.find_comsol_root_for_profile(_PROFILE)


def find_comsol_root() -> Path:
    return find_comsol55_root()


def get_comsol_bin_dir(root: Path | None = None) -> Path:
    return _base.get_comsol_bin_dir(_PROFILE, root)


def find_jdt_jar(root: Path) -> Path | None:
    return _base.find_jdt_jar(root)


def collect_comsol55_jars(root: Path) -> list[Path]:
    return _base.collect_comsol_jars(root)


def get_comsol55_info(root: Path | None = None) -> dict[str, Any]:
    return _base.get_comsol_info(_PROFILE, root)


def to_safe_path(path: Path | str) -> str:
    return _base.to_safe_path(path)


def java_temp_roots(base: Path) -> Any:
    return _base.java_temp_roots(base)


def java_temp_options(work: Path) -> dict[str, Any]:
    return _base.java_temp_options(work)


def java_work_arg(path: Path) -> str:
    return _base.java_work_arg(path)


def launcher_root(configured: Path) -> Any:
    return _base.launcher_root(configured, prefix="c55_root_")


def record_launcher_root(result: dict[str, Any], configured: Path, used: Path) -> None:
    _base.record_launcher_root(result, configured, used)


def standalone_library_path_flag(root: Path) -> list[str]:
    return _base.standalone_library_path_flag(root, _PROFILE)


def standalone_env(
    root: Path, work: Path, base_env: dict[str, str] | None = None
) -> dict[str, str]:
    return _base.standalone_env(root, work, _PROFILE, base_env=base_env)


def comsol_solver_lock(
    lock_dir: Path | str | None = None,
    timeout_sec: float = 3600.0,
) -> Any:
    return _base.comsol_solver_lock(_PROFILE, lock_dir=lock_dir, timeout_sec=timeout_sec)


def extra_comsolbatch_args() -> list[str]:
    return _base.extra_comsolbatch_args(_PROFILE)


def compile_classpath(root: Path, work: Path, extra_dirs: list[Path] | None = None) -> str:
    return _base.compile_classpath(root, work, _PROFILE, extra_dirs=extra_dirs)


def runtime_classpath_args(
    root: Path, work: Path, extra_dirs: list[Path] | None = None
) -> list[str]:
    return _base.runtime_classpath_args(root, work, _PROFILE, extra_dirs=extra_dirs)


def compile_java_sources(
    root: Path,
    sources: list[Path],
    work_dir: Path,
    *,
    required_classes: list[Path] | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> None:
    _base.compile_java_sources(
        root,
        sources,
        work_dir,
        _PROFILE,
        required_classes=required_classes,
        process_runner=process_runner,
        timeout_sec=timeout_sec,
    )


def prepare_graphics_preferences(root: Path, work: Path) -> tuple[Path, dict[str, str]]:
    return _base.prepare_graphics_preferences(root, work, _PROFILE)


def encode_standalone_args(args: list[str], *, root: Path | None = None) -> list[str]:
    return _base.encode_standalone_args(args, root=root)


def build_standalone_java_cmd(
    root: Path,
    work: Path,
    main_class: str,
    encoded_args: list[str],
    *,
    is_graphics: bool = False,
    extra_cp_dirs: list[Path] | None = None,
) -> tuple[list[str], Path | None, dict[str, str], dict[str, str]]:
    return _base.build_standalone_java_cmd(
        root,
        work,
        main_class,
        encoded_args,
        _PROFILE,
        is_graphics=is_graphics,
        extra_cp_dirs=extra_cp_dirs,
    )


def ensure_bridge_compiled(
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    force: bool = False,
) -> Path:
    resolved_root = root or find_comsol55_root()
    root_key = resolved_root.resolve()
    class_dir = _JAVA_DIR / "bin"
    main_class = class_dir / f"{_PROFILE.bridge_class}.class"
    standalone_class = class_dir / f"{_PROFILE.standalone_class}.class"
    universal_class = class_dir / f"{_PROFILE.universal_class}.class"
    sources = [_JAVA_DIR / name for name in UNIVERSAL_CLASS_NAMES]
    for src in sources:
        if not src.is_file():
            raise ComsolConnectionError(f"Missing COMSOL 5.5 Java bridge source: {src}")

    if not force and process_runner is None:
        cached = _CLASS_CACHE.get(root_key)
        if cached and cached.is_file() and standalone_class.is_file() and universal_class.is_file():
            newest_src = max(s.stat().st_mtime for s in sources)
            oldest_cls = min(
                main_class.stat().st_mtime,
                standalone_class.stat().st_mtime,
                universal_class.stat().st_mtime,
            )
            if oldest_cls >= newest_src:
                return cached

    lock_path = class_dir / ".compile.lock"
    class_dir.mkdir(parents=True, exist_ok=True)
    with file_publish_lock(lock_path, timeout_sec=120.0):
        newest_src = max(s.stat().st_mtime for s in sources)
        classes = [main_class, standalone_class, universal_class]
        if (
            not force
            and process_runner is None
            and all(c.is_file() for c in classes)
            and min(c.stat().st_mtime for c in classes) >= newest_src
        ):
            _CLASS_CACHE[root_key] = main_class
            return main_class
        compile_java_sources(
            resolved_root,
            sources,
            class_dir,
            required_classes=classes,
            process_runner=process_runner,
            timeout_sec=180.0,
        )
        if process_runner is None:
            _CLASS_CACHE[root_key] = main_class
        return main_class


def _run_standalone(
    root: Path,
    class_file: Path,
    args: list[str],
    *,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> subprocess.CompletedProcess:
    run_process = subprocess.run if process_runner is None else process_runner
    is_gfx = bool(args and args[0] in GRAPHICS_COMMANDS)
    encoded_args = _base.encode_standalone_args(args, root=root)
    with _base.java_workdir("c55_standalone_") as work:
        cmd, prefs_dir, seed_hashes, env = _base.build_standalone_java_cmd(
            root,
            work,
            _PROFILE.standalone_class,
            encoded_args,
            _PROFILE,
            is_graphics=is_gfx,
            extra_cp_dirs=[class_file.parent],
        )
        kwargs: dict[str, Any] = {
            "cwd": str(work),
            "env": env,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "check": False,
        }
        if timeout_sec is not None:
            kwargs["timeout"] = timeout_sec
        proc = run_process(cmd, **kwargs)
        if prefs_dir is not None:
            try:
                setattr(proc, "graphics_preferences_dir", str(prefs_dir))
                setattr(proc, "graphics_preference_seed_hashes", seed_hashes)
            except AttributeError:
                pass
        return proc


def _batch_startup_failure(
    proc: subprocess.CompletedProcess,
    data: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _base.batch_startup_failure(proc, data)


def _run_bridge(
    args: list[str],
    *,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    configured_root = root or find_comsol55_root()
    with launcher_root(configured_root) as resolved_root:
        result = _base.run_bridge_at_root(
            args,
            resolved_root,
            _PROFILE,
            ensure_compiled_fn=ensure_bridge_compiled,
            run_standalone_fn=_run_standalone,
            process_runner=process_runner,
            timeout_sec=timeout_sec,
            batch_startup_failure_fn=_batch_startup_failure,
        )
    record_launcher_root(result, configured_root, resolved_root)
    return result


# Compatibility hooks expected by comsol_mcp_core.toolbox
def _java_workdir(prefix: str = "c55_execjava_") -> Any:
    return _base.java_workdir(prefix)


def _compile_classpath(root: Path, work: Path) -> str:
    return compile_classpath(root, work)


def _runtime_classpath(root: Path, work: Path, classpath: str) -> list[str]:
    del classpath
    return runtime_classpath_args(root, work)


def _java_process_options(root: Path, work: Path) -> dict[str, Any]:
    return {"env": standalone_env(root, work)}


def _java_work_arg(path: Path) -> str:
    return java_work_arg(path)


def _standalone_processor_flags(java_exe: Path) -> list[str]:
    del java_exe
    return []


def _graphics_preference_seed_dir(root: Path) -> Path:
    found = _base.graphics_preference_seed_dir(root, _PROFILE)
    if found is None:
        return Path.home() / ".comsol" / _PROFILE.user_prefs_subdir
    return found


def _standalone_preference(
    root: Path, process_runner: Callable[..., Any] | None, args: list[str] | None = None
) -> str | None:
    return _base.standalone_preference(root, _PROFILE, process_runner, args)


def _extra_comsolbatch_args() -> list[str]:
    return extra_comsolbatch_args()


def _run_batch(
    root: Path,
    process_runner: Callable[..., subprocess.CompletedProcess] | None,
    cmd: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    del root
    runner = subprocess.run if process_runner is None else process_runner
    with _base.native_temp_options(prefix="c55_native_tmp_") as opts:
        merged = dict(kwargs)
        env = dict(opts.get("env") or os.environ)
        if "env" in merged and isinstance(merged["env"], dict):
            env.update(merged["env"])
        merged["env"] = env
        return runner(cmd, **merged)


def _native_required() -> bool:
    return _base.native_required(_PROFILE)


def _record_batch_setup(
    data: dict[str, Any],
    proc: subprocess.CompletedProcess,
    root: Path,
    process_runner: Callable[..., Any] | None,
) -> None:
    del proc, root, process_runner
    extra = extra_comsolbatch_args()
    if extra:
        data["comsolbatch_args"] = extra


def _remember_recovery(root: Path, process_runner: Callable[..., Any] | None) -> None:
    _base.remember_recovery(root, _PROFILE, process_runner)


def _workflow_needs_solver_lock(workflow_plan: dict[str, Any]) -> bool:
    return _base.workflow_needs_solver_lock(workflow_plan)


def downsample_bridge_payload(payload: dict[str, Any], max_bytes: int = 50000) -> dict[str, Any]:
    return _base.downsample_bridge_payload(payload, max_bytes=max_bytes)


def run_command(
    args: list[str],
    *,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    return _run_bridge(args, root=root, process_runner=process_runner, timeout_sec=timeout_sec)


def inspect_api(root: Path | None = None) -> dict[str, Any]:
    return _run_bridge(["inspect-api"], root=root)


def inspect_model(model_path: Path | str, root: Path | None = None) -> dict[str, Any]:
    return _base.inspect_model_cmd(model_path, run_bridge_fn=_run_bridge, root=root)


def update_parameter(
    model_path: Path | str,
    output_path: Path | str,
    param_name: str,
    param_expr: str,
    descr: str = "",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    return _base.update_parameter_cmd(
        model_path,
        output_path,
        param_name,
        param_expr,
        descr=descr,
        allow_overwrite=allow_overwrite,
        run_bridge_fn=_run_bridge,
        root=root,
    )


def run_study(
    model_path: Path | str,
    output_path: Path | str,
    study_tag: str,
    tlist_override: str = "",
    rtol_override: str = "",
    maxstep_override: str = "",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    return _base.run_study_cmd(
        model_path,
        output_path,
        study_tag,
        tlist_override=tlist_override,
        rtol_override=rtol_override,
        maxstep_override=maxstep_override,
        allow_overwrite=allow_overwrite,
        run_bridge_fn=_run_bridge,
        root=root,
    )


def discover_catalog(
    include_hidden: bool = False,
    include_deprecated: bool = False,
    check_licenses: bool = True,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.discover_catalog_cmd(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=check_licenses,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def inspect_interface_command(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.inspect_interface_cmd(
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def create_blank_model(
    output_path: Path | str,
    *,
    dim: int = 3,
    axisymmetric: bool = False,
    name: str = "Model",
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    mesh_tag: str = "mesh1",
    length_unit: str = "m",
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.create_blank_model_cmd(
        output_path,
        dim=dim,
        axisymmetric=axisymmetric,
        name=name,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        mesh_tag=mesh_tag,
        length_unit=length_unit,
        allow_overwrite=allow_overwrite,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def run_workflow_command(
    workflow_plan: dict[str, Any],
    *,
    source_model: Path | str | None = None,
    output_model: Path | str | None = None,
    staged_exports: tuple[tuple[Path, Path, str], ...] = (),
    allow_overwrite: bool = False,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.run_workflow_cmd(
        workflow_plan,
        source_model=source_model,
        output_model=output_model,
        staged_exports=staged_exports,
        allow_overwrite=allow_overwrite,
        lock_dir=lock_dir,
        profile=_PROFILE,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def inspect_node_command(
    model_path: Path | str,
    target: str | dict[str, Any],
    *,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.inspect_node_cmd(
        model_path,
        target,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def eval_expressions_command(
    model_path: Path | str,
    eval_spec: dict[str, Any],
    *,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.eval_expressions_cmd(
        model_path,
        eval_spec,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def export_to_java_command(
    model_path: Path | str,
    output_java_path: Path | str,
    *,
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.export_to_java_cmd(
        model_path,
        output_java_path,
        allow_overwrite=allow_overwrite,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def export_image_command(
    model_path: Path | str,
    output_image_path: Path | str,
    plot_tag: str,
    *,
    width: int = 1200,
    height: int = 800,
    solnum: int | str | None = None,
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    return _base.export_image_cmd(
        model_path,
        output_image_path,
        plot_tag,
        width=width,
        height=height,
        solnum=solnum,
        allow_overwrite=allow_overwrite,
        run_bridge_fn=_run_bridge,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


__all__ = [
    "ApiUnsupportedError",
    "ComsolConnectionError",
    "ComsolError",
    "ERR_API_UNSUPPORTED",
    "ERR_COMSOL_CONNECTION_FAILED",
    "ERR_INVALID_PARAMETER",
    "ERR_INVALID_UNIT",
    "ERR_MODEL_NOT_FOUND",
    "ERR_MODEL_VALIDATION_FAILED",
    "ERR_NODE_NOT_FOUND",
    "ERR_SOLVER_FAILED",
    "GRAPHICS_COMMANDS",
    "InvalidParameterError",
    "InvalidUnitError",
    "ModelNotFoundError",
    "ModelValidationError",
    "NodeNotFoundError",
    "SolverFailedError",
    "UNIVERSAL_CLASS_NAMES",
    "UNIVERSAL_COMMANDS",
    "_atomic_publish_new_file",
    "_is_comsol55_root",
    "_is_file_locked",
    "_posix_rename_noreplace",
    "_safe_quarantine_move",
    "_safe_quarantine_move_dir",
    "build_standalone_java_cmd",
    "collect_comsol55_jars",
    "compile_classpath",
    "compile_java_sources",
    "compute_file_hash",
    "comsol_solver_lock",
    "create_blank_model",
    "discover_catalog",
    "downsample_bridge_payload",
    "ensure_bridge_compiled",
    "eval_expressions_command",
    "export_image_command",
    "export_to_java_command",
    "extra_comsolbatch_args",
    "file_publish_lock",
    "find_comsol55_root",
    "find_comsol_root",
    "find_jdt_jar",
    "get_comsol55_info",
    "get_comsol_bin_dir",
    "inspect_api",
    "inspect_interface_command",
    "inspect_model",
    "inspect_node_command",
    "is_pid_alive",
    "is_task_active",
    "java_temp_options",
    "java_temp_roots",
    "java_work_arg",
    "launcher_root",
    "list_quarantine_records",
    "map_error",
    "prepare_graphics_preferences",
    "publish_staging_file",
    "publish_staging_group",
    "quarantine_staging_dir",
    "quarantine_staging_file",
    "record_launcher_root",
    "recover_unclaimed_staging",
    "run_command",
    "run_study",
    "run_workflow_command",
    "runtime_classpath_args",
    "standalone_env",
    "standalone_library_path_flag",
    "sys",
    "task_staging_session",
    "to_safe_path",
    "update_parameter",
]
