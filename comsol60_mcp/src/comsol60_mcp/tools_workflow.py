"""MCP tool handlers for COMSOL 6.0 model inspection, 6-stage modeling, solving, and Java meta-tools."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, StrictBool, StrictInt

from . import java_bridge as _bridge
from . import preflight
from .license_probe import LicenseMode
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
from .toolbox import (
    apply_advanced_apis as _tb_apply_advanced_apis,
)
from .toolbox import (
    apply_definitions as _tb_apply_definitions,
)
from .toolbox import (
    apply_geometry as _tb_apply_geometry,
)
from .toolbox import (
    apply_material as _tb_apply_material,
)
from .toolbox import (
    apply_mesh as _tb_apply_mesh,
)
from .toolbox import (
    apply_physics as _tb_apply_physics,
)
from .toolbox import (
    apply_postprocess as _tb_apply_postprocess,
)
from .toolbox import (
    create_and_run_study as _tb_create_and_run_study,
)
from .toolbox import (
    create_model as _tb_create_model,
)
from .toolbox import (
    evaluate_results as _tb_evaluate_results,
)
from .toolbox import (
    execute_java as _tb_execute_java,
)
from .toolbox import (
    export_image as _tb_export_image,
)
from .toolbox import (
    export_to_java as _tb_export_to_java,
)
from .toolbox import (
    inspect_node as _tb_inspect_node,
)
from .toolbox import (
    manage_nodes as _tb_manage_nodes,
)
from .toolbox import (
    manage_study_solver as _tb_manage_study_solver,
)
from .toolbox import (
    run_workflow as _tb_run_workflow,
)
from .toolbox import (
    set_parameters as _tb_set_parameters,
)

_Timeout = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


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
    """Validate source, output, timeout, and lock directory paths consistently."""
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


def _sync_preflight(
    source: str | None,
    output: str | None,
    disk: int | None,
    memory: int | None,
    memory_profile: dict[str, Any] | None,
    license_check: LicenseMode,
    license_products: list[str] | None,
) -> dict[str, Any] | None:
    """Gate synchronous solver tools without depending on the background job store."""
    if blocked := preflight.version_block(False):
        return blocked
    report = run_guarded(
        "solve_preflight",
        preflight.check_resources,
        Path(source) if source else None,
        Path(output) if output else None,
        None,
        min_free_disk_bytes=disk,
        min_available_memory_bytes=memory,
        memory_profile=memory_profile,
        license_check=license_check,
        license_products=license_products,
    )
    if report["status"] == "ERROR":
        return report
    if not report.get("ready"):
        return format_error(
            preflight.failure_code(report),
            "Solve blocked by preflight",
            extra={"preflight": report},
        )
    return None


def inspect_model(model_path: str) -> dict[str, Any]:
    """Read-only inspection of a COMSOL 6.0 .mph model hierarchy, parameters, components, and studies."""
    if err := check_paths(model_path, None, require_source=True):
        return err
    p = Path(model_path)
    return run_guarded("inspect_model", _bridge.inspect_model, p)


def inspect_node(
    model_path: str,
    target: str | dict[str, Any],
    timeout_sec: _Timeout = 120.0,
) -> dict[str, Any]:
    """Read-only inspection of a specific model node's properties, allowed values, and selections."""
    if err := check_paths(model_path, None, timeout_sec, require_source=True):
        return err
    choices = (
        (target.get("node_path"), target.get("category"))
        if isinstance(target, dict)
        else (target,)
    )
    if not any(isinstance(item, str) and item.strip() for item in choices):
        return invalid("target requires a nonblank node_path or category")
    p = Path(model_path)
    return run_guarded(
        "inspect_node",
        _tb_inspect_node,
        p,
        target,
        timeout_sec=timeout_sec,
    )


def create_model(
    output_path: str,
    dim: StrictInt = 3,
    name: str = "Model",
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    mesh_tag: str = "mesh1",
    length_unit: str = "m",
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 120.0,
    axisymmetric: bool = False,
) -> dict[str, Any]:
    """Create a fresh blank COMSOL 6.0 .mph model (dim 0..3, optional axisymmetric) with staging."""
    err = check_paths(
        None, output_path, timeout_sec, allow_overwrite=allow_overwrite, require_output=True
    )
    if err is not None:
        return err
    if type(dim) is not int or dim not in range(4):
        return invalid("dim must be an integer from 0 through 3")
    if axisymmetric and dim not in (1, 2):
        return invalid("Axisymmetric geometry requires dim=1 or dim=2")
    return run_guarded(
        "create_model",
        _tb_create_model,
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
    )


def set_parameters(
    source_model: str,
    output_model: str,
    parameters: dict[str, Any] | list[dict[str, Any]],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Set a parameter map or a list of parameter-group actions on a model copy."""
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
    return run_guarded(
        "set_parameters",
        _tb_set_parameters,
        Path(source_model),
        Path(output_model),
        parameters,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def apply_geometry(
    source_model: str | None,
    output_model: str | None,
    operations: list[dict[str, Any]],
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Apply geometry primitives, Booleans, named selections, and build operations via CoW."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if err := check_operations("operations", operations):
        return err
    if not operations:
        return invalid("operations cannot be empty")
    return run_guarded(
        "apply_geometry",
        _tb_apply_geometry,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        operations,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def apply_material(
    source_model: str | None,
    output_model: str | None,
    material: dict[str, Any] | list[dict[str, Any]],
    comp_tag: str | None = "comp1",
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Create and configure materials and constitutive property groups on a model copy."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if not isinstance(material, dict):
        if err := check_operations("material", material):
            return err
        if not material:
            return invalid("material cannot be an empty list")
    return run_guarded(
        "apply_material",
        _tb_apply_material,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        material,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def apply_physics(
    source_model: str | None,
    output_model: str | None,
    physics_list: list[dict[str, Any]],
    multiphysics_list: list[dict[str, Any]] | None = None,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Add physics interfaces, boundary/domain features, and multiphysics couplings via CoW."""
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
    return run_guarded(
        "apply_physics",
        _tb_apply_physics,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        physics_list,
        multiphysics_list=multiphysics_list,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def apply_mesh(
    source_model: str | None,
    output_model: str | None,
    mesh_spec: dict[str, Any],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 600.0,
) -> dict[str, Any]:
    """Configure and build a COMSOL 6.0 mesh sequence on a model copy."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    return run_guarded(
        "apply_mesh",
        _tb_apply_mesh,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        mesh_spec,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def create_and_run_study(
    source_model: str | None,
    output_model: str | None,
    study_spec: dict[str, Any],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
) -> dict[str, Any]:
    """Create a study, configure solver tolerances/timesteps, and solve under license lock."""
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
    err = _sync_preflight(
        source_model,
        output_model,
        min_free_disk_bytes,
        min_available_memory_bytes,
        memory_profile,
        license_check,
        license_products,
    )
    if err is not None:
        return err
    return run_guarded(
        "create_and_run_study",
        _tb_create_and_run_study,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        study_spec,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
        allow_overwrite=allow_overwrite,
    )


def run_workflow(
    plan: dict[str, Any],
    source_model: str | None = None,
    output_model: str | None = None,
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
) -> dict[str, Any]:
    """Execute a complete declarative multi-stage COMSOL 6.0 modeling workflow with CoW and staging."""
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
        or _bridge._workflow_needs_solver_lock(plan)
    ):
        err = _sync_preflight(
            source_model,
            output_model,
            min_free_disk_bytes,
            min_available_memory_bytes,
            memory_profile,
            license_check,
            license_products,
        )
        if err is not None:
            return err
    return run_guarded(
        "run_workflow",
        _tb_run_workflow,
        plan,
        source_model=Path(source_model) if source_model is not None else None,
        output_model=Path(output_model) if output_model is not None else None,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
    )


def evaluate_results(
    model_path: str,
    evaluations: list[dict[str, Any]] | dict[str, Any],
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Evaluate derived numerical KPIs/expressions on a solved model without mutating it."""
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
    p = Path(model_path)
    return run_guarded(
        "evaluate_results",
        _tb_evaluate_results,
        p,
        evaluations,
        timeout_sec=timeout_sec,
    )


def export_to_java(
    model_path: str,
    output_java_path: str,
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 120.0,
) -> dict[str, Any]:
    """Export a COMSOL 6.0 .mph model to readable Java API source (.java) via atomic staging."""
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
    return run_guarded(
        "export_to_java",
        _tb_export_to_java,
        Path(model_path),
        Path(output_java_path),
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def export_image(
    model_path: str,
    output_image_path: str,
    plot_tag: str,
    width: StrictInt = 1200,
    height: StrictInt = 800,
    solnum: StrictInt | str | None = None,
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 180.0,
) -> dict[str, Any]:
    """Render a PlotGroup to an offscreen PNG image using isolated software rendering."""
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
    return run_guarded(
        "export_image",
        _tb_export_image,
        Path(model_path),
        Path(output_image_path),
        plot_tag,
        width=width,
        height=height,
        solnum=solnum,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def execute_java(
    java_snippet: str,
    source_model: str | None = None,
    output_model: str | None = None,
    is_graphics: bool = False,
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
    lock_dir: str | None = None,
    standalone: bool = False,
) -> dict[str, Any]:
    """Compile and run a custom COMSOL 6.0 Java 11 snippet in an isolated JVM with CoW + staging."""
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
        if err := _sync_preflight(source_model, output_model, None, None, None, "off", None):
            return err
    return run_guarded(
        "execute_java",
        _tb_execute_java,
        java_snippet,
        source_model=Path(source_model) if source_model is not None else None,
        output_model=Path(output_model) if output_model is not None else None,
        is_graphics=is_graphics,
        standalone=standalone,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
    )


def apply_definitions(
    source_model: str | None,
    output_model: str | None,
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
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
    extra_dims: list[dict[str, Any]] | None = None,
    mass_properties: list[dict[str, Any]] | None = None,
    thermodynamics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Apply model metadata, parameter groups, functions, variables, couplings, thermodynamics, and definitions via CoW."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if model is not None and (err := check_operations("model", model)):
        return err
    if _bridge._workflow_needs_solver_lock({"model": model}):
        if err := _sync_preflight(source_model, output_model, None, None, None, "off", None):
            return err
    resolved_geom_tag = geom_tag if (isinstance(geom_tag, str) and geom_tag.strip()) else "geom1"
    return run_guarded(
        "apply_definitions",
        _tb_apply_definitions,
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
    )


def apply_advanced_apis(
    source_model: str | None,
    output_model: str | None,
    extra_dims: list[dict[str, Any]] | None = None,
    mass_properties: list[dict[str, Any]] | None = None,
    thermodynamics: list[dict[str, Any]] | None = None,
    reduced_models: list[dict[str, Any]] | None = None,
    external_interfaces: list[dict[str, Any]] | None = None,
    low_level_fem: list[dict[str, Any]] | None = None,
    comp_tag: str | None = "comp1",
    geom_tag: str | None = "geom1",
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Apply extended COMSOL 6.0 Model APIs (extra_dims, mass_properties, thermodynamics, reduced_models, external_interfaces, low_level_fem) via CoW."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if external_interfaces is not None and (
        err := check_operations("external_interfaces", external_interfaces)
    ):
        return err
    if _bridge._workflow_needs_solver_lock({"external_interfaces": external_interfaces}):
        if err := _sync_preflight(source_model, output_model, None, None, None, "off", None):
            return err
    resolved_geom_tag = geom_tag if (isinstance(geom_tag, str) and geom_tag.strip()) else "geom1"
    return run_guarded(
        "apply_advanced_apis",
        _tb_apply_advanced_apis,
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
    )


def manage_study_solver(
    source_model: str | None,
    output_model: str | None,
    study: dict[str, Any] | list[dict[str, Any]] | None = None,
    solver_sequences: list[dict[str, Any]] | None = None,
    batch: list[dict[str, Any]] | None = None,
    solver_events: list[dict[str, Any]] | None = None,
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
) -> dict[str, Any]:
    """Manage studies, solver sequences, batch sweeps, and solver events via CoW under solver lock."""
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
    err = _sync_preflight(
        source_model,
        output_model,
        min_free_disk_bytes,
        min_available_memory_bytes,
        memory_profile,
        license_check,
        license_products,
    )
    if err is not None:
        return err
    return run_guarded(
        "manage_study_solver",
        _tb_manage_study_solver,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        study=study,
        solver_sequences=solver_sequences,
        batch=batch,
        solver_events=solver_events,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=Path(lock_dir) if lock_dir is not None else None,
    )


def apply_postprocess(
    source_model: str | None,
    output_model: str | None,
    postprocess: dict[str, Any],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Apply datasets, numerical evaluations, tables, evaluation groups, plots, and exports via CoW."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    return run_guarded(
        "apply_postprocess",
        _tb_apply_postprocess,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        postprocess,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


def manage_nodes(
    source_model: str | None,
    output_model: str | None,
    node_ops: list[dict[str, Any]],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
    comp_tag: str = "comp1",
) -> dict[str, Any]:
    """Perform generic lifecycle node CRUD (remove, set_active, set_label, duplicate, modify_properties) via CoW."""
    err = check_paths(source_model, output_model, timeout_sec, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if err := check_operations("node_ops", node_ops):
        return err
    if not node_ops:
        return invalid("node_ops cannot be empty")
    return run_guarded(
        "manage_nodes",
        _tb_manage_nodes,
        Path(source_model) if source_model is not None else None,
        Path(output_model) if output_model is not None else None,
        node_ops,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
    )


__all__ = [
    "apply_advanced_apis",
    "apply_definitions",
    "apply_geometry",
    "apply_material",
    "apply_mesh",
    "apply_physics",
    "apply_postprocess",
    "check_operations",
    "check_paths",
    "check_plan",
    "create_and_run_study",
    "create_model",
    "evaluate_results",
    "execute_java",
    "export_image",
    "export_to_java",
    "inspect_model",
    "inspect_node",
    "invalid",
    "manage_nodes",
    "manage_study_solver",
    "run_workflow",
    "set_parameters",
]
