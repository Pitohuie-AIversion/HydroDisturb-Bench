"""MCP tool handlers for COMSOL 6.0 model inspection, 6-stage modeling, solving, and Java meta-tools."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field, StrictBool, StrictInt

import comsol_mcp_core.tools_workflow as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.tools_workflow import check_operations, check_paths, check_plan, invalid

from . import java_bridge as _bridge
from . import mesh_convergence, preflight
from .license_probe import LicenseMode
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


def inspect_model(model_path: str) -> dict[str, Any]:
    """Read-only inspection of a COMSOL 6.0 .mph model hierarchy, parameters, components, and studies."""
    return _core.inspect_model_impl(
        model_path,
        bridge_mod=_bridge,
        profile=_PROFILE,
        post_inspect_fn=mesh_convergence.remember_inspection,
    )


def inspect_node(
    model_path: str,
    target: str | dict[str, Any],
    timeout_sec: _Timeout = 120.0,
) -> dict[str, Any]:
    """Read-only inspection of a specific model node's properties, allowed values, and selections."""
    return _core.inspect_node_impl(
        model_path, target, timeout_sec=timeout_sec, tb_fn=_tb_inspect_node, profile=_PROFILE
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
    return _core.create_model_impl(
        output_path,
        dim=dim,
        name=name,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        mesh_tag=mesh_tag,
        length_unit=length_unit,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        axisymmetric=axisymmetric,
        tb_fn=_tb_create_model,
        profile=_PROFILE,
    )


def set_parameters(
    source_model: str,
    output_model: str,
    parameters: dict[str, Any] | list[dict[str, Any]],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Set a parameter map or a list of parameter-group actions on a model copy."""
    return _core.set_parameters_impl(
        source_model,
        output_model,
        parameters,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_set_parameters,
        profile=_PROFILE,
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
    return _core.apply_geometry_impl(
        source_model,
        output_model,
        operations,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_apply_geometry,
        profile=_PROFILE,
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
    return _core.apply_material_impl(
        source_model,
        output_model,
        material,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_apply_material,
        profile=_PROFILE,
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
    return _core.apply_physics_impl(
        source_model,
        output_model,
        physics_list,
        multiphysics_list=multiphysics_list,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_apply_physics,
        profile=_PROFILE,
    )


def apply_mesh(
    source_model: str | None,
    output_model: str | None,
    mesh_spec: dict[str, Any],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 600.0,
) -> dict[str, Any]:
    """Configure and build a COMSOL 6.0 mesh sequence on a model copy."""
    return _core.apply_mesh_impl(
        source_model,
        output_model,
        mesh_spec,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_apply_mesh,
        profile=_PROFILE,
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
    return _core.create_and_run_study_impl(
        source_model,
        output_model,
        study_spec,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        min_free_disk_bytes=min_free_disk_bytes,
        min_available_memory_bytes=min_available_memory_bytes,
        memory_profile=memory_profile,
        license_check=license_check,
        license_products=license_products,
        tb_fn=_tb_create_and_run_study,
        preflight_mod=preflight,
        profile=_PROFILE,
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
    return _core.run_workflow_impl(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        min_free_disk_bytes=min_free_disk_bytes,
        min_available_memory_bytes=min_available_memory_bytes,
        memory_profile=memory_profile,
        license_check=license_check,
        license_products=license_products,
        tb_fn=_tb_run_workflow,
        bridge_mod=_bridge,
        preflight_mod=preflight,
        profile=_PROFILE,
    )


def evaluate_results(
    model_path: str,
    evaluations: list[dict[str, Any]] | dict[str, Any],
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Evaluate derived numerical KPIs/expressions on a solved model without mutating it."""
    return _core.evaluate_results_impl(
        model_path,
        evaluations,
        timeout_sec=timeout_sec,
        tb_fn=_tb_evaluate_results,
        profile=_PROFILE,
    )


def export_to_java(
    model_path: str,
    output_java_path: str,
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 120.0,
) -> dict[str, Any]:
    """Export a COMSOL 6.0 .mph model to readable Java API source (.java) via atomic staging."""
    return _core.export_to_java_impl(
        model_path,
        output_java_path,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_export_to_java,
        profile=_PROFILE,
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
    return _core.export_image_impl(
        model_path,
        output_image_path,
        plot_tag,
        width=width,
        height=height,
        solnum=solnum,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_export_image,
        profile=_PROFILE,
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
    """Compile and run a custom COMSOL 6.0 Java snippet in an isolated JVM with CoW + staging."""
    return _core.execute_java_impl(
        java_snippet,
        source_model=source_model,
        output_model=output_model,
        is_graphics=is_graphics,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        standalone=standalone,
        tb_fn=_tb_execute_java,
        preflight_mod=preflight,
        profile=_PROFILE,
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
    """Apply model metadata, parameter groups, functions, variables, couplings, and definitions via CoW."""
    return _core.apply_definitions_impl(
        source_model,
        output_model,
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
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        extra_dims=extra_dims,
        mass_properties=mass_properties,
        thermodynamics=thermodynamics,
        tb_fn=_tb_apply_definitions,
        bridge_mod=_bridge,
        preflight_mod=preflight,
        profile=_PROFILE,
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
    """Apply extended COMSOL 6.0 Model APIs via CoW."""
    return _core.apply_advanced_apis_impl(
        source_model,
        output_model,
        extra_dims=extra_dims,
        mass_properties=mass_properties,
        thermodynamics=thermodynamics,
        reduced_models=reduced_models,
        external_interfaces=external_interfaces,
        low_level_fem=low_level_fem,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_apply_advanced_apis,
        bridge_mod=_bridge,
        preflight_mod=preflight,
        profile=_PROFILE,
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
    return _core.manage_study_solver_impl(
        source_model,
        output_model,
        study=study,
        solver_sequences=solver_sequences,
        batch=batch,
        solver_events=solver_events,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        min_free_disk_bytes=min_free_disk_bytes,
        min_available_memory_bytes=min_available_memory_bytes,
        memory_profile=memory_profile,
        license_check=license_check,
        license_products=license_products,
        tb_fn=_tb_manage_study_solver,
        preflight_mod=preflight,
        profile=_PROFILE,
    )


def apply_postprocess(
    source_model: str | None,
    output_model: str | None,
    postprocess: dict[str, Any],
    allow_overwrite: StrictBool = False,
    timeout_sec: _Timeout = 300.0,
) -> dict[str, Any]:
    """Apply datasets, numerical evaluations, tables, evaluation groups, plots, and exports via CoW."""
    return _core.apply_postprocess_impl(
        source_model,
        output_model,
        postprocess,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        tb_fn=_tb_apply_postprocess,
        profile=_PROFILE,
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
    return _core.manage_nodes_impl(
        source_model,
        output_model,
        node_ops,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        comp_tag=comp_tag,
        tb_fn=_tb_manage_nodes,
        profile=_PROFILE,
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
