"""Shared MCP tool handler implementations for COMSOL workflow, modeling, and Java meta-tools."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import mesh_convergence
from .compatibility import PROFILE_64, ComsolVersionProfile, check_model_version_compat
from .safety import (
    ERR_COW_VIOLATION,
    ERR_INVALID_PARAMETER,
    exception_to_error_response,
    format_error,
    run_guarded,
    validate_cow_paths,
)
from .toolbox import (
    _RAW_WIRE_LIST_KEYS,
    _java_may_run_solver,
)
from .toolbox import apply_advanced_apis as _default_apply_advanced_apis
from .toolbox import apply_definitions as _default_apply_definitions
from .toolbox import apply_geometry as _default_apply_geometry
from .toolbox import apply_material as _default_apply_material
from .toolbox import apply_mesh as _default_apply_mesh
from .toolbox import apply_physics as _default_apply_physics
from .toolbox import apply_postprocess as _default_apply_postprocess
from .toolbox import create_and_run_study as _default_create_and_run_study
from .toolbox import create_model as _default_create_model
from .toolbox import evaluate_results as _default_evaluate_results
from .toolbox import execute_java as _default_execute_java
from .toolbox import export_image as _default_export_image
from .toolbox import export_to_java as _default_export_to_java
from .toolbox import inspect_node as _default_inspect_node
from .toolbox import manage_nodes as _default_manage_nodes
from .toolbox import manage_study_solver as _default_manage_study_solver
from .toolbox import run_workflow as _default_run_workflow
from .toolbox import set_parameters as _default_set_parameters


def invalid(message: str) -> dict[str, Any]:
    return format_error(ERR_INVALID_PARAMETER, message)


def check_paths(
    source: str | None,
    output: str | None,
    timeout_sec: float = 120.0,
    *,
    allow_overwrite: bool = False,
    lock_dir: str | None = None,
    require_source: bool = False,
    require_output: bool = False,
    suffix: str = ".mph",
) -> dict[str, Any] | None:
    """Validate workflow file paths, CoW semantics, and timeout before calling COMSOL."""
    if type(timeout_sec) not in (int, float) or not 0 < timeout_sec <= sys.float_info.max:
        return invalid("timeout_sec must be a finite positive number")
    if type(allow_overwrite) is not bool:
        return invalid("allow_overwrite must be a boolean")
    for name, value, required in (
        ("source model", source, require_source),
        ("output file", output, require_output),
        ("lock_dir", lock_dir, False),
    ):
        if value is None and not required:
            continue
        if not isinstance(value, (str, Path)) or not str(value).strip() or "\0" in str(value):
            return invalid(f"Expected a nonblank path for {name}")
    try:
        err = validate_cow_paths(source, output, allow_overwrite=allow_overwrite)
        if err:
            return err
        if output is not None:
            dst = Path(output)
            if dst.suffix.lower() != suffix:
                return invalid(f"Expected a {suffix} output file")
            if dst.exists():
                if not dst.is_file():
                    return invalid("Expected a regular output file")
                if source is not None and dst.samefile(source):
                    return format_error(ERR_COW_VIOLATION, "Output aliases the source model")
            if dst.parent.exists() and not dst.parent.is_dir():
                return invalid("The output parent must be a directory")
        if lock_dir is not None:
            lock = Path(lock_dir)
            if lock.exists() and not lock.is_dir():
                return invalid("lock_dir must be a directory")
    except (OSError, ValueError, RuntimeError) as exc:
        return exception_to_error_response(exc)
    return None


def check_operations(name: str, items: Any) -> dict[str, Any] | None:
    """Validate workflow operation arrays before passing to toolbox/Java."""
    if not isinstance(items, list):
        return invalid(f"{name} must be an array of objects")
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return invalid(f"{name}[{index}] must be an object")
        if "action" in item and (not isinstance(item["action"], str) or not item["action"].strip()):
            return invalid(f"{name}[{index}].action must be a nonblank string")
    return None


def check_plan(plan: dict[str, Any]) -> dict[str, Any] | None:
    """Validate both typed workflow sections and flat Java action arrays."""
    if not isinstance(plan, dict):
        return invalid("plan must be an object")
    for key in (*_RAW_WIRE_LIST_KEYS, "postprocess", "parameters"):
        if key not in plan:
            continue
        value = plan[key]
        if key in ("mesh", "study", "postprocess"):
            if value is None:
                continue
            if isinstance(value, dict):
                value = [value]
        if key == "parameters" and isinstance(value, dict):
            if "actions" not in value or not isinstance(value["actions"], list):
                continue
            value = value["actions"]
        if err := check_operations(key, value):
            return err
    return None


def sync_preflight(
    source: str | None,
    output: str | None,
    disk: int | None,
    memory: int | None,
    memory_profile: dict[str, Any] | None,
    license_check: str,
    license_products: list[str] | None,
    *,
    preflight_mod: Any,
    logger_name: str = "comsol_mcp_core",
) -> dict[str, Any] | None:
    """Gate synchronous solver tools without depending on the background job store."""
    if blocked := preflight_mod.version_block(False):
        return blocked
    report = run_guarded(
        "solve_preflight",
        preflight_mod.check_resources,
        Path(source) if source else None,
        Path(output) if output else None,
        None,
        min_free_disk_bytes=disk,
        min_available_memory_bytes=memory,
        memory_profile=memory_profile,
        license_check=license_check,
        license_products=license_products,
        logger_name=logger_name,
    )
    if report["status"] == "ERROR":
        return report
    if not report.get("ready"):
        return format_error(
            preflight_mod.failure_code(report),
            "Solve blocked by preflight",
            extra={"preflight": report},
        )
    return None


def inspect_model_impl(
    model_path: str,
    *,
    bridge_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
    post_inspect_fn: Callable[[Path, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    if err := check_paths(model_path, None, require_source=True):
        return err
    p = Path(model_path)

    def _run() -> dict[str, Any]:
        info = bridge_mod.inspect_model(p)
        compat = check_model_version_compat(p, profile.version, raise_on_mismatch=False)
        if compat.get("is_zip_mph"):
            info["version_compatibility"] = compat
        callback = mesh_convergence.remember_inspection if post_inspect_fn is None else post_inspect_fn
        callback(p, info)
        return info

    return run_guarded("inspect_model", _run, logger_name=profile.logger_name)


def inspect_node_impl(
    model_path: str,
    target: str | dict[str, Any],
    *,
    timeout_sec: float = 120.0,
    tb_fn: Callable[..., dict[str, Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    if err := check_paths(model_path, None, timeout_sec, require_source=True):
        return err
    choices = (target.get("node_path"), target.get("category")) if isinstance(target, dict) else (target,)
    if not any(isinstance(item, str) and item.strip() for item in choices):
        return invalid("target requires a nonblank node_path or category")
    fn = _default_inspect_node if tb_fn is None else tb_fn
    return run_guarded(
        "inspect_node",
        fn,
        Path(model_path),
        target,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def create_model_impl(
    output_path: str,
    *,
    dim: int = 3,
    name: str = "Model",
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    mesh_tag: str = "mesh1",
    length_unit: str = "m",
    allow_overwrite: bool = False,
    timeout_sec: float = 120.0,
    axisymmetric: bool = False,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        None, output_path, timeout_sec, allow_overwrite=allow_overwrite, require_output=True
    )
    if err is not None:
        return err
    if type(dim) is not int or dim not in range(4):
        return invalid("dim must be an integer from 0 through 3")
    if axisymmetric and dim not in (1, 2):
        return invalid("Axisymmetric geometry requires dim=1 or dim=2")
    fn = _default_create_model if tb_fn is None else tb_fn
    return run_guarded(
        "create_model",
        fn,
        Path(output_path),
        dim=dim,
        axisymmetric=axisymmetric,
        name=name,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        mesh_tag=mesh_tag,
        length_unit=length_unit,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def set_parameters_impl(
    source_model: str,
    output_model: str,
    parameters: dict[str, Any] | list[dict[str, Any]],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        source_model,
        output_model,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        require_source=True,
        require_output=True,
    )
    if err is not None:
        return err
    if not parameters or not isinstance(parameters, (dict, list)):
        return invalid("parameters must be a nonempty object or list of parameter actions")
    if isinstance(parameters, list) and (err := check_operations("parameters", parameters)):
        return err
    fn = _default_set_parameters if tb_fn is None else tb_fn
    return run_guarded(
        "set_parameters",
        fn,
        Path(source_model),
        Path(output_model),
        parameters,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def apply_geometry_impl(
    source_model: str | None,
    output_model: str | None,
    operations: list[dict[str, Any]],
    *,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if err := check_operations("operations", operations):
        return err
    if not operations:
        return invalid("operations cannot be empty")
    fn = _default_apply_geometry if tb_fn is None else tb_fn
    return run_guarded(
        "apply_geometry",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        operations,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def apply_material_impl(
    source_model: str | None,
    output_model: str | None,
    material: dict[str, Any] | list[dict[str, Any]],
    *,
    comp_tag: str | None = "comp1",
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if not isinstance(material, dict):
        if err := check_operations("material", material):
            return err
        if not material:
            return invalid("material cannot be an empty list")
    fn = _default_apply_material if tb_fn is None else tb_fn
    return run_guarded(
        "apply_material",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        material,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def apply_physics_impl(
    source_model: str | None,
    output_model: str | None,
    physics_list: list[dict[str, Any]],
    *,
    multiphysics_list: list[dict[str, Any]] | None = None,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if err := check_operations("physics_list", physics_list):
        return err
    if multiphysics_list is not None and (
        err := check_operations("multiphysics_list", multiphysics_list)
    ):
        return err
    if not physics_list and not multiphysics_list:
        return invalid("Provide at least one physics interface or multiphysics coupling")
    fn = _default_apply_physics if tb_fn is None else tb_fn
    return run_guarded(
        "apply_physics",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        physics_list,
        multiphysics_list=multiphysics_list,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def apply_mesh_impl(
    source_model: str | None,
    output_model: str | None,
    mesh_spec: dict[str, Any],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float = 600.0,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    fn = _default_apply_mesh if tb_fn is None else tb_fn
    return run_guarded(
        "apply_mesh",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        mesh_spec,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def create_and_run_study_impl(
    source_model: str | None,
    output_model: str | None,
    study_spec: dict[str, Any],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: str = "off",
    license_products: list[str] | None = None,
    tb_fn: Callable[..., Any] | None = None,
    preflight_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        source_model,
        output_model,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        lock_dir=lock_dir,
    )
    if err is not None:
        return err
    if not isinstance(study_spec, dict):
        return invalid("study_spec must be an object")
    if err := check_operations("study_spec", [study_spec]):
        return err
    err = sync_preflight(
        source_model,
        output_model,
        min_free_disk_bytes,
        min_available_memory_bytes,
        memory_profile,
        license_check,
        license_products,
        preflight_mod=preflight_mod,
        logger_name=profile.logger_name,
    )
    if err is not None:
        return err
    fn = _default_create_and_run_study if tb_fn is None else tb_fn
    return run_guarded(
        "create_and_run_study",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        study_spec,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
        allow_overwrite=allow_overwrite,
        logger_name=profile.logger_name,
    )


def run_workflow_impl(
    plan: dict[str, Any],
    *,
    source_model: str | None = None,
    output_model: str | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: str = "off",
    license_products: list[str] | None = None,
    tb_fn: Callable[..., Any] | None = None,
    bridge_mod: Any,
    preflight_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        source_model,
        output_model,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        lock_dir=lock_dir,
    )
    if err is not None:
        return err
    if err := check_plan(plan):
        return err
    if (
        min_free_disk_bytes is not None
        or min_available_memory_bytes is not None
        or memory_profile is not None
        or license_check != "off"
        or license_products is not None
        or isinstance(plan.get("study"), dict)
        or any(plan.get(key) for key in ("study", "solver_sequences", "batch", "solver_events"))
        or bridge_mod._workflow_needs_solver_lock(plan)
    ):
        err = sync_preflight(
            source_model,
            output_model,
            min_free_disk_bytes,
            min_available_memory_bytes,
            memory_profile,
            license_check,
            license_products,
            preflight_mod=preflight_mod,
            logger_name=profile.logger_name,
        )
        if err is not None:
            return err
    fn = _default_run_workflow if tb_fn is None else tb_fn
    return run_guarded(
        "run_workflow",
        fn,
        plan,
        source_model=Path(source_model) if source_model is not None else None,
        output_model=Path(output_model) if output_model is not None else None,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
        logger_name=profile.logger_name,
    )


def evaluate_results_impl(
    model_path: str,
    evaluations: list[dict[str, Any]] | dict[str, Any],
    *,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., dict[str, Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    if err := check_paths(model_path, None, timeout_sec, require_source=True):
        return err
    items = (
        evaluations.get("evaluations", [evaluations])
        if isinstance(evaluations, dict)
        else evaluations
    )
    if err := check_operations("evaluations", items):
        return err
    for i, item in enumerate(items):
        expressions = item.get("expressions")
        if not isinstance(expressions, list) or not expressions or not all(
            isinstance(expr, str) and expr.strip() for expr in expressions
        ):
            return invalid(f"evaluations[{i}].expressions requires nonblank expressions")
    fn = _default_evaluate_results if tb_fn is None else tb_fn
    return run_guarded(
        "evaluate_results",
        fn,
        Path(model_path),
        evaluations,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def export_to_java_impl(
    model_path: str,
    output_java_path: str,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float = 120.0,
    tb_fn: Callable[..., dict[str, Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        model_path,
        output_java_path,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        require_source=True,
        require_output=True,
        suffix=".java",
    )
    if err is not None:
        return err
    fn = _default_export_to_java if tb_fn is None else tb_fn
    return run_guarded(
        "export_to_java",
        fn,
        Path(model_path),
        Path(output_java_path),
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def export_image_impl(
    model_path: str,
    output_image_path: str,
    plot_tag: str,
    *,
    width: int = 1200,
    height: int = 800,
    solnum: int | str | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float = 180.0,
    tb_fn: Callable[..., dict[str, Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        model_path,
        output_image_path,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        require_source=True,
        require_output=True,
        suffix=".png",
    )
    if err is not None:
        return err
    if not isinstance(plot_tag, str) or not plot_tag.strip():
        return invalid("plot_tag must be a nonblank string")
    if any(type(v) is not int or v <= 0 for v in (width, height)):
        return invalid("width and height must be positive integers")
    if solnum is not None and not (
        (type(solnum) is int and solnum > 0) or (isinstance(solnum, str) and solnum.strip())
    ):
        return invalid("solnum must be a positive integer, COMSOL selector or null")
    fn = _default_export_image if tb_fn is None else tb_fn
    return run_guarded(
        "export_image",
        fn,
        Path(model_path),
        Path(output_image_path),
        plot_tag,
        width=width,
        height=height,
        solnum=solnum,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def execute_java_impl(
    java_snippet: str,
    *,
    source_model: str | None = None,
    output_model: str | None = None,
    is_graphics: bool = False,
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    lock_dir: str | None = None,
    standalone: bool = False,
    tb_fn: Callable[..., dict[str, Any]] | None = None,
    preflight_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        source_model,
        output_model,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        lock_dir=lock_dir,
    )
    if err is not None:
        return err
    if not isinstance(java_snippet, str) or not java_snippet.strip():
        return invalid("java_snippet cannot be blank")
    if _java_may_run_solver(java_snippet):
        if err := sync_preflight(
            source_model,
            output_model,
            None,
            None,
            None,
            "off",
            None,
            preflight_mod=preflight_mod,
            logger_name=profile.logger_name,
        ):
            return err
    fn = _default_execute_java if tb_fn is None else tb_fn
    return run_guarded(
        "execute_java",
        fn,
        java_snippet,
        source_model=Path(source_model) if source_model is not None else None,
        output_model=Path(output_model) if output_model is not None else None,
        is_graphics=is_graphics,
        standalone=standalone,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
        logger_name=profile.logger_name,
    )


def apply_definitions_impl(
    source_model: str | None,
    output_model: str | None,
    *,
    model: list[dict[str, Any]] | None = None,
    param_groups: list[dict[str, Any]] | None = None,
    functions: list[dict[str, Any]] | None = None,
    variables: list[dict[str, Any]] | None = None,
    couplings: list[dict[str, Any]] | None = None,
    coord_systems: list[dict[str, Any]] | None = None,
    selections: list[dict[str, Any]] | None = None,
    pairs: list[dict[str, Any]] | None = None,
    common: list[dict[str, Any]] | None = None,
    probes: list[dict[str, Any]] | None = None,
    views: list[dict[str, Any]] | None = None,
    comp_tag: str | None = "comp1",
    geom_tag: str | None = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    extra_dims: list[dict[str, Any]] | None = None,
    mass_properties: list[dict[str, Any]] | None = None,
    thermodynamics: list[dict[str, Any]] | None = None,
    tb_fn: Callable[..., Any] | None = None,
    bridge_mod: Any,
    preflight_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if model is not None and (err := check_operations("model", model)):
        return err
    if bridge_mod._workflow_needs_solver_lock({"model": model}):
        if err := sync_preflight(
            source_model,
            output_model,
            None,
            None,
            None,
            "off",
            None,
            preflight_mod=preflight_mod,
            logger_name=profile.logger_name,
        ):
            return err
    resolved_geom_tag = geom_tag if (isinstance(geom_tag, str) and geom_tag.strip()) else "geom1"
    fn = _default_apply_definitions if tb_fn is None else tb_fn
    return run_guarded(
        "apply_definitions",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        model=model,
        param_groups=param_groups,
        functions=functions,
        variables=variables,
        couplings=couplings,
        coord_systems=coord_systems,
        selections=selections,
        pairs=pairs,
        common=common,
        probes=probes,
        views=views,
        comp_tag=comp_tag,
        geom_tag=resolved_geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        extra_dims=extra_dims,
        mass_properties=mass_properties,
        thermodynamics=thermodynamics,
        logger_name=profile.logger_name,
    )


def apply_advanced_apis_impl(
    source_model: str | None,
    output_model: str | None,
    *,
    extra_dims: list[dict[str, Any]] | None = None,
    mass_properties: list[dict[str, Any]] | None = None,
    thermodynamics: list[dict[str, Any]] | None = None,
    reduced_models: list[dict[str, Any]] | None = None,
    external_interfaces: list[dict[str, Any]] | None = None,
    low_level_fem: list[dict[str, Any]] | None = None,
    comp_tag: str | None = "comp1",
    geom_tag: str | None = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., Any] | None = None,
    bridge_mod: Any,
    preflight_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if external_interfaces is not None and (
        err := check_operations("external_interfaces", external_interfaces)
    ):
        return err
    if bridge_mod._workflow_needs_solver_lock({"external_interfaces": external_interfaces}):
        if err := sync_preflight(
            source_model,
            output_model,
            None,
            None,
            None,
            "off",
            None,
            preflight_mod=preflight_mod,
            logger_name=profile.logger_name,
        ):
            return err
    resolved_geom_tag = geom_tag if (isinstance(geom_tag, str) and geom_tag.strip()) else "geom1"
    fn = _default_apply_advanced_apis if tb_fn is None else tb_fn
    return run_guarded(
        "apply_advanced_apis",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        extra_dims=extra_dims,
        mass_properties=mass_properties,
        thermodynamics=thermodynamics,
        reduced_models=reduced_models,
        external_interfaces=external_interfaces,
        low_level_fem=low_level_fem,
        comp_tag=comp_tag,
        geom_tag=resolved_geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def manage_study_solver_impl(
    source_model: str | None,
    output_model: str | None,
    *,
    study: dict[str, Any] | list[dict[str, Any]] | None = None,
    solver_sequences: list[dict[str, Any]] | None = None,
    batch: list[dict[str, Any]] | None = None,
    solver_events: list[dict[str, Any]] | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: str = "off",
    license_products: list[str] | None = None,
    tb_fn: Callable[..., Any] | None = None,
    preflight_mod: Any,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(
        source_model,
        output_model,
        timeout_sec,
        allow_overwrite=allow_overwrite,
        lock_dir=lock_dir,
    )
    if err is not None:
        return err
    for key, value in (
        ("study", [study] if isinstance(study, dict) else study),
        ("solver_sequences", solver_sequences),
        ("batch", batch),
        ("solver_events", solver_events),
    ):
        if value is not None and (err := check_operations(key, value)):
            return err
    err = sync_preflight(
        source_model,
        output_model,
        min_free_disk_bytes,
        min_available_memory_bytes,
        memory_profile,
        license_check,
        license_products,
        preflight_mod=preflight_mod,
        logger_name=profile.logger_name,
    )
    if err is not None:
        return err
    fn = _default_manage_study_solver if tb_fn is None else tb_fn
    return run_guarded(
        "manage_study_solver",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        study=study,
        solver_sequences=solver_sequences,
        batch=batch,
        solver_events=solver_events,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
        logger_name=profile.logger_name,
    )


def apply_postprocess_impl(
    source_model: str | None,
    output_model: str | None,
    postprocess: dict[str, Any],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    fn = _default_apply_postprocess if tb_fn is None else tb_fn
    return run_guarded(
        "apply_postprocess",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        postprocess,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


def manage_nodes_impl(
    source_model: str | None,
    output_model: str | None,
    node_ops: list[dict[str, Any]],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    comp_tag: str = "comp1",
    tb_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if err := check_operations("node_ops", node_ops):
        return err
    if not node_ops:
        return invalid("node_ops cannot be empty")
    fn = _default_manage_nodes if tb_fn is None else tb_fn
    return run_guarded(
        "manage_nodes",
        fn,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        node_ops,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        logger_name=profile.logger_name,
    )


__all__ = [
    "apply_advanced_apis_impl",
    "apply_definitions_impl",
    "apply_geometry_impl",
    "apply_material_impl",
    "apply_mesh_impl",
    "apply_physics_impl",
    "apply_postprocess_impl",
    "check_operations",
    "check_paths",
    "check_plan",
    "create_and_run_study_impl",
    "create_model_impl",
    "evaluate_results_impl",
    "execute_java_impl",
    "export_image_impl",
    "export_to_java_impl",
    "inspect_model_impl",
    "inspect_node_impl",
    "invalid",
    "manage_nodes_impl",
    "manage_study_solver_impl",
    "run_workflow_impl",
    "set_parameters_impl",
    "sync_preflight",
]
