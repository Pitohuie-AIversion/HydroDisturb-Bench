"""MCP tool handlers for COMSOL model inspection, 6-stage modeling, solving, and Java meta-tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..comsol_java import bridge as _bridge
from ..comsol_toolbox import (
    apply_advanced_apis as _tb_apply_advanced_apis,
)
from ..comsol_toolbox import (
    apply_definitions as _tb_apply_definitions,
)
from ..comsol_toolbox import (
    apply_geometry as _tb_apply_geometry,
)
from ..comsol_toolbox import (
    apply_material as _tb_apply_material,
)
from ..comsol_toolbox import (
    apply_mesh as _tb_apply_mesh,
)
from ..comsol_toolbox import (
    apply_physics as _tb_apply_physics,
)
from ..comsol_toolbox import (
    apply_postprocess as _tb_apply_postprocess,
)
from ..comsol_toolbox import (
    create_and_run_study as _tb_create_and_run_study,
)
from ..comsol_toolbox import (
    create_model as _tb_create_model,
)
from ..comsol_toolbox import (
    evaluate_results as _tb_evaluate_results,
)
from ..comsol_toolbox import (
    execute_java as _tb_execute_java,
)
from ..comsol_toolbox import (
    export_image as _tb_export_image,
)
from ..comsol_toolbox import (
    export_to_java as _tb_export_to_java,
)
from ..comsol_toolbox import (
    inspect_node as _tb_inspect_node,
)
from ..comsol_toolbox import (
    manage_nodes as _tb_manage_nodes,
)
from ..comsol_toolbox import (
    manage_study_solver as _tb_manage_study_solver,
)
from ..comsol_toolbox import (
    run_workflow as _tb_run_workflow,
)
from ..comsol_toolbox import (
    set_parameters as _tb_set_parameters,
)
from . import preflight
from .license_probe import LicenseMode
from .safety import (
    ERR_MODEL_NOT_FOUND,
    format_error,
    run_guarded,
    validate_cow_paths,
)


def _sync_preflight(
    source: str | None, output: str | None, disk: int | None, memory: int | None,
    memory_profile: dict[str, Any] | None, license_check: LicenseMode, license_products: list[str] | None,
) -> dict[str, Any] | None:
    """Gate synchronous solver tools without depending on the background job store."""
    report = run_guarded(
        "solve_preflight", preflight.check_resources,
        Path(source) if source else None, Path(output) if output else None, None,
        min_free_disk_bytes=disk, min_available_memory_bytes=memory,
        memory_profile=memory_profile, license_check=license_check, license_products=license_products,
    )
    if report["status"] == "ERROR":
        return report
    if not report.get("ready"):
        return format_error(
            preflight.failure_code(report), "Solve blocked by preflight",
            extra={"preflight": report},
        )
    return None


def inspect_model(model_path: str) -> dict[str, Any]:
    """Read-only inspection of a COMSOL .mph model hierarchy, parameters, components, and studies."""
    p = Path(model_path)
    if not p.is_file():
        return format_error(ERR_MODEL_NOT_FOUND, f"Model file does not exist: {p}")
    return run_guarded("inspect_model", _bridge.inspect_model, p)


def inspect_node(
    model_path: str,
    target: str | dict[str, Any],
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    """Read-only inspection of a specific model node's properties, allowed values, and selections."""
    p = Path(model_path)
    if not p.is_file():
        return format_error(ERR_MODEL_NOT_FOUND, f"Model file does not exist: {p}")
    return run_guarded(
        "inspect_node",
        _tb_inspect_node,
        p,
        target,
        timeout_sec=timeout_sec,
    )


def create_model(
    output_path: str,
    dim: int = 3,
    name: str = "Model",
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    mesh_tag: str = "mesh1",
    length_unit: str = "m",
    allow_overwrite: bool = False,
    timeout_sec: float = 120.0,
    axisymmetric: bool = False,
) -> dict[str, Any]:
    """Create a fresh blank COMSOL .mph model (dim 0..3, optional axisymmetric) with staging."""
    err = validate_cow_paths(None, output_path, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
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
    parameters: dict[str, Any],
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Set global parameters on a Copy-on-Write copy of a COMSOL model."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Apply geometry primitives, Booleans, named selections, and build operations via CoW."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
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
    comp_tag: str = "comp1",
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Create and configure materials and constitutive property groups on a model copy."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Add physics interfaces, boundary/domain features, and multiphysics couplings via CoW."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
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
    allow_overwrite: bool = False,
    timeout_sec: float = 600.0,
) -> dict[str, Any]:
    """Configure and build a COMSOL mesh sequence on a model copy."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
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
    allow_overwrite: bool = False,
    timeout_sec: float = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
) -> dict[str, Any]:
    """Create a study, configure solver tolerances/timesteps, and solve under license lock."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    err = _sync_preflight(
        source_model, output_model, min_free_disk_bytes, min_available_memory_bytes,
        memory_profile, license_check, license_products,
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
    allow_overwrite: bool = False,
    timeout_sec: float = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
) -> dict[str, Any]:
    """Execute a complete declarative multi-stage COMSOL modeling workflow with CoW and staging."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    if (
        min_free_disk_bytes is not None or min_available_memory_bytes is not None
        or memory_profile is not None or license_check != "off" or license_products is not None
        or any(plan.get(key) for key in ("study", "solver_sequences", "batch", "solver_events"))
    ):
        err = _sync_preflight(
            source_model, output_model, min_free_disk_bytes, min_available_memory_bytes,
            memory_profile, license_check, license_products,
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
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Evaluate derived numerical KPIs/expressions on a solved model without mutating it."""
    p = Path(model_path)
    if not p.is_file():
        return format_error(ERR_MODEL_NOT_FOUND, f"Model file does not exist: {p}")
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
    allow_overwrite: bool = False,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    """Export a COMSOL .mph model to readable Java API source (.java) via atomic staging."""
    err = validate_cow_paths(model_path, output_java_path, allow_overwrite=allow_overwrite)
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
    width: int = 1200,
    height: int = 800,
    solnum: int | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float = 180.0,
) -> dict[str, Any]:
    """Render a PlotGroup to an offscreen PNG image using isolated software rendering."""
    err = validate_cow_paths(model_path, output_image_path, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    lock_dir: str | None = None,
    standalone: bool = False,
) -> dict[str, Any]:
    """Compile and run a custom COMSOL Java API snippet in an isolated JVM with CoW + staging."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    extra_dims: list[dict[str, Any]] | None = None,
    mass_properties: list[dict[str, Any]] | None = None,
    thermodynamics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Apply model metadata, parameter groups, functions, variables, couplings, and definitions via CoW."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Apply extended COMSOL Model APIs (extra_dims, mass_properties, thermodynamics, reduced_models, external_interfaces, low_level_fem) via CoW."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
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
    allow_overwrite: bool = False,
    timeout_sec: float = 1800.0,
    lock_dir: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
) -> dict[str, Any]:
    """Manage studies, solver sequences, batch sweeps, and solver events via CoW under solver lock."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
    err = _sync_preflight(
        source_model, output_model, min_free_disk_bytes, min_available_memory_bytes,
        memory_profile, license_check, license_products,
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Apply datasets, numerical evaluations, tables, evaluation groups, plots, and exports via CoW."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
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
    allow_overwrite: bool = False,
    timeout_sec: float = 300.0,
    comp_tag: str = "comp1",
) -> dict[str, Any]:
    """Perform generic lifecycle node CRUD (remove, set_active, set_label, duplicate, modify_properties) via CoW."""
    err = validate_cow_paths(source_model, output_model, allow_overwrite=allow_overwrite)
    if err is not None:
        return err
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
    "create_and_run_study",
    "create_model",
    "evaluate_results",
    "execute_java",
    "export_image",
    "export_to_java",
    "inspect_model",
    "inspect_node",
    "manage_nodes",
    "manage_study_solver",
    "run_workflow",
    "set_parameters",
]
