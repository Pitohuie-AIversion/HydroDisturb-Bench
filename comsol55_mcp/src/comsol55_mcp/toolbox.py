"""COMSOL 5.5 high-level modeling toolbox adapter delegating to comsol_mcp_core.toolbox."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import comsol_mcp_core.toolbox as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
from comsol_mcp_core.toolbox import _RAW_WIRE_LIST_KEYS, _java_may_run_solver

from . import java_bridge as _bridge


def create_model(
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
    timeout_sec: float | None = 120.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _core.create_model(
        output_path,
        dim=dim,
        axisymmetric=axisymmetric,
        name=name,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        mesh_tag=mesh_tag,
        length_unit=length_unit,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        bridge_mod=_bridge,
    )


def run_workflow(
    workflow: Any,
    *,
    source_model: Path | str | None = None,
    output_model: Path | str | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 1800.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.run_workflow(
        workflow,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def set_parameters(
    source_model: Path | str,
    output_model: Path | str,
    parameters: Any,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.set_parameters(
        source_model,
        output_model,
        parameters,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def apply_geometry(
    source_model: Path | str | None,
    output_model: Path | str | None,
    operations: list[Any],
    *,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.apply_geometry(
        source_model,
        output_model,
        operations,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def apply_material(
    source_model: Path | str | None,
    output_model: Path | str | None,
    material: Any,
    *,
    comp_tag: str | None = "comp1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.apply_material(
        source_model,
        output_model,
        material,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def apply_physics(
    source_model: Path | str | None,
    output_model: Path | str | None,
    physics_list: list[Any],
    *,
    multiphysics_list: list[Any] | None = None,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.apply_physics(
        source_model,
        output_model,
        physics_list,
        multiphysics_list=multiphysics_list,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def apply_mesh(
    source_model: Path | str | None,
    output_model: Path | str | None,
    mesh: Any,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 600.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.apply_mesh(
        source_model,
        output_model,
        mesh,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def create_and_run_study(
    source_model: Path | str | None,
    output_model: Path | str | None,
    study: Any,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 1800.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.create_and_run_study(
        source_model,
        output_model,
        study,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def apply_definitions(
    source_model: Path | str | None,
    output_model: Path | str | None,
    **kwargs: Any,
) -> Any:
    return _core.apply_definitions(
        source_model, output_model, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def apply_advanced_apis(
    source_model: Path | str | None,
    output_model: Path | str | None,
    **kwargs: Any,
) -> Any:
    return _core.apply_advanced_apis(
        source_model, output_model, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def apply_functions(
    source_model: Path | str | None,
    output_model: Path | str | None,
    functions: list[Any],
    **kwargs: Any,
) -> Any:
    return _core.apply_functions(
        source_model, output_model, functions, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def apply_variables(
    source_model: Path | str | None,
    output_model: Path | str | None,
    variables: list[Any],
    **kwargs: Any,
) -> Any:
    return _core.apply_variables(
        source_model, output_model, variables, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def apply_couplings(
    source_model: Path | str | None,
    output_model: Path | str | None,
    couplings: list[Any],
    **kwargs: Any,
) -> Any:
    return _core.apply_couplings(
        source_model, output_model, couplings, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def apply_coord_systems(
    source_model: Path | str | None,
    output_model: Path | str | None,
    coord_systems: list[Any],
    **kwargs: Any,
) -> Any:
    return _core.apply_coord_systems(
        source_model, output_model, coord_systems, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def manage_study_solver(
    source_model: Path | str | None,
    output_model: Path | str | None,
    **kwargs: Any,
) -> Any:
    return _core.manage_study_solver(
        source_model, output_model, profile=_PROFILE, bridge_mod=_bridge, **kwargs
    )


def apply_postprocess(
    source_model: Path | str | None,
    output_model: Path | str | None,
    postprocess: Any,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.apply_postprocess(
        source_model,
        output_model,
        postprocess,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def manage_nodes(
    source_model: Path | str | None,
    output_model: Path | str | None,
    node_ops: list[Any],
    *,
    comp_tag: str = "comp1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.manage_nodes(
        source_model,
        output_model,
        node_ops,
        comp_tag=comp_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def get_api_manifest(
    *,
    subsystem: str = "",
    include_catalog_ids: bool = False,
    check_licenses: bool = True,
    use_runtime: bool = True,
    catalog: Any = None,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: Any = None,
) -> Any:
    return _core.get_api_manifest(
        subsystem=subsystem,
        include_catalog_ids=include_catalog_ids,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        catalog=catalog,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
        profile=_PROFILE if profile is None else profile,
        bridge_mod=_bridge,
    )


def inspect_interface(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    use_runtime: bool = True,
    catalog: Any = None,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: Any = None,
) -> dict[str, Any]:
    return _core.inspect_interface(
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        catalog=catalog,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
        profile=_PROFILE if profile is None else profile,
        bridge_mod=_bridge,
    )


def check_preconditions(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    raise_on_blocked: bool = False,
    use_runtime: bool = True,
    catalog: Any = None,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
) -> Any:
    return _core.check_preconditions(
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        raise_on_blocked=raise_on_blocked,
        use_runtime=use_runtime,
        catalog=catalog,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def evaluate_results(
    model_path: Path | str,
    evaluations: Any,
    *,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _core.evaluate_results(
        model_path,
        evaluations,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        bridge_mod=_bridge,
    )


def inspect_node(
    model_path: str | Path,
    target: str | dict[str, Any],
    *,
    timeout_sec: float | None = 120.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _core.inspect_node(
        model_path,
        target,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def export_to_java(
    model_path: Path | str,
    output_java_path: Path | str,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 120.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _core.export_to_java(
        model_path,
        output_java_path,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        bridge_mod=_bridge,
    )


def export_image(
    model_path: Path | str,
    output_image_path: Path | str,
    plot_tag: str,
    *,
    width: int = 1200,
    height: int = 800,
    solnum: int | str | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 180.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _core.export_image(
        model_path,
        output_image_path,
        plot_tag,
        width=width,
        height=height,
        solnum=solnum,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        root=root,
        process_runner=process_runner,
        bridge_mod=_bridge,
    )


def _render_dynamic_executor_java(java_snippet: str, *, is_graphics: bool) -> str:
    return _core._render_dynamic_executor_java(
        java_snippet,
        is_graphics=is_graphics,
        solver_prefs_env=_PROFILE.solver_prefs_env,
        profile_version=_PROFILE.version,
        jna_present=_PROFILE.jna_present,
    )


def execute_java(
    java_snippet: str,
    *,
    source_model: Path | str | None = None,
    output_model: Path | str | None = None,
    is_graphics: bool = False,
    standalone: bool = False,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
    compile_process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _core.execute_java(
        java_snippet,
        source_model=source_model,
        output_model=output_model,
        is_graphics=is_graphics,
        standalone=standalone,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
        compile_process_runner=compile_process_runner,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


__all__ = [
    "_RAW_WIRE_LIST_KEYS",
    "_java_may_run_solver",
    "_render_dynamic_executor_java",
    "apply_advanced_apis",
    "apply_coord_systems",
    "apply_couplings",
    "apply_definitions",
    "apply_functions",
    "apply_geometry",
    "apply_material",
    "apply_mesh",
    "apply_physics",
    "apply_postprocess",
    "apply_variables",
    "check_preconditions",
    "create_and_run_study",
    "create_model",
    "evaluate_results",
    "execute_java",
    "export_image",
    "export_to_java",
    "get_api_manifest",
    "inspect_interface",
    "inspect_node",
    "manage_nodes",
    "manage_study_solver",
    "run_workflow",
    "set_parameters",
]
