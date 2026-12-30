"""AI-ready FastMCP / MCPServer entrypoint for COMSOL Multiphysics 6.0."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.server_registry import (
    create_mcp_instance,
    load_mcp_server_class,
    register_core_extensions,
)

from . import java_bridge as _bridge
from .identity import SERVER_VERSION
from .jobs import (
    assess_mesh_convergence,
    assess_restart_accuracy,
    assess_solver_repeatability,
    assess_time_step_convergence,
    cancel_job,
    compare_solver_runs,
    estimate_restart_timescale,
    get_job_status,
    list_checkpoints,
    list_jobs,
    read_checkpoint_series,
    read_restart_trial_series,
    resume_job,
    submit_solve,
)
from .resources import (
    get_api_manifest_resource,
    get_catalog_resource,
    get_environment_resource,
    get_full_catalog_resource,
    get_interface_resource,
    get_model_resource,
    multiphysics_workflow_sop,
)
from .response_chunks import read_response_chunk
from .safety import configure_stderr_logging
from .tools_catalog import (
    discover_catalog,
    get_api_manifest,
    inspect_environment,
    inspect_interface,
    search_couplings,
    search_physics,
)
from .tools_workflow import (
    apply_advanced_apis,
    apply_definitions,
    apply_geometry,
    apply_material,
    apply_mesh,
    apply_physics,
    apply_postprocess,
    create_and_run_study,
    create_model,
    evaluate_results,
    execute_java,
    export_image,
    export_to_java,
    inspect_model,
    inspect_node,
    manage_nodes,
    manage_study_solver,
    run_workflow,
    set_parameters,
)

_INSTALL_HINT = (
    "The 'mcp' dependency is required to run the COMSOL 6.0 MCP server. "
    "Install it with: pip install -e ."
)

SERVER_INSTRUCTIONS = (
    "COMSOL Multiphysics 6.0 MCP Server (`comsol-multiphysics-60`). "
    "Follow next_offset until null for jobs, checkpoints and metric series. "
    "Use read_checkpoint_series with a checkpoint index from list_checkpoints and a metric_name "
    "from quality_checks to read verified transient values. For stopped jobs, use read_restart_trial_series "
    "to inspect rejected reference errors in failed_restart_trials separately from accepted checkpoints. "
    "Use estimate_restart_timescale for a read-only COMSOL inspection of selected checkpoint field derivatives. "
    "For _full_response use read_response_chunk on this connection. "
    "Use assess_time_step_convergence with 3 to 8 completed job IDs ordered from coarse to fine. "
    "For mesh sensitivity call assess_mesh_convergence with 3 to 8 jobs at matching BDF settings, "
    "component_tag and mesh_tag; missing source inspections open COMSOL without solving. "
    "Use compare_solver_runs for two completed jobs at identical BDF settings, "
    "assess_solver_repeatability for 2 to 8 matching jobs, and assess_restart_accuracy for 1 to 8 "
    "completed restart jobs against their continuous references without starting COMSOL. "
    "For long solves use submit_solve, list_jobs, get_job_status, list_checkpoints, cancel_job and resume_job. "
    "Preview submit_solve or resume_job with preflight_only=True and check preflight.ready. "
    "Use memory_profile for comparable measured peaks. license_check='entitlement' checks coverage "
    "and 'checkout' tests a temporary seat. Both launch a local JVM even on previews. "
    "Inspect recovery and job_diagnosis on failure before explicitly resuming. "
    "For transient BDF accuracy, compare restarted segments with a continuous run at the same "
    "bdf_steps_per_interval. To gate each restart, supply reference_job_id of a continuous "
    "job and max_abs_error in matching quality_checks, optionally max_first_new_error. "
    "Discover exact installed modules, physics interfaces, multiphysics couplings, and all 28 COMSOL 6.0 "
    "lifecycle subsystems via inspect_environment / discover_catalog / search_physics / search_couplings / "
    "get_api_manifest / inspect_interface; "
    "inspect existing models with inspect_model / inspect_node; "
    "build and solve across all Model API lifecycle stages (apply_definitions, apply_geometry, "
    "set_parameters, apply_material, apply_physics, apply_mesh, create_and_run_study, "
    "manage_study_solver, apply_postprocess, apply_advanced_apis, manage_nodes, run_workflow) with strict "
    "Copy-on-Write (CoW), SHA-256 verification, atomic staging, and cross-process solver locking; "
    "and render offscreen PNGs via export_image or reverse-engineer/extend via export_to_java / execute_java "
    "(OpenJDK 11 javac; 6.4-only APIs fail closed with API_UNSUPPORTED)."
)


_load_mcp_server_class = load_mcp_server_class


def create_server(*, log_level: str = "INFO") -> Any:
    """Create and configure the COMSOL Multiphysics 6.0 MCP server instance."""
    server, resource_security_cls = create_mcp_instance(
        "comsol-multiphysics-60",
        server_version=SERVER_VERSION,
        instructions=SERVER_INSTRUCTIONS,
        log_level=log_level,
        logger_name=_PROFILE.logger_name,
        configure_logging_fn=configure_stderr_logging,
    )

    # 1. Job, series, convergence, chunked response & catalog discovery tools (21)
    for tool in (
        submit_solve,
        get_job_status,
        list_jobs,
        list_checkpoints,
        read_checkpoint_series,
        read_restart_trial_series,
        estimate_restart_timescale,
        assess_mesh_convergence,
        assess_restart_accuracy,
        assess_solver_repeatability,
        assess_time_step_convergence,
        compare_solver_runs,
        cancel_job,
        resume_job,
        read_response_chunk,
    ):
        server.add_tool(tool, name=tool.__name__, description=tool.__doc__)

    server.add_tool(
        inspect_environment,
        name="inspect_environment",
        description=(
            "Inspect the loaded MCP build, COMSOL 6.0 root/toolchain (OpenJDK 11 + javac), "
            "licensed products, plugin JARs, catalog counts, and 6.4 diff summary. "
            "Use use_runtime=false to check without starting COMSOL."
        ),
    )
    server.add_tool(
        discover_catalog,
        name="discover_catalog",
        description=(
            "Discover installed COMSOL 6.0 physics interfaces, multiphysics couplings, "
            "and license availability."
        ),
    )
    server.add_tool(
        search_physics,
        name="search_physics",
        description=(
            "Search COMSOL 6.0 physics interfaces by keyword, module, spatial dimension (0-3), "
            "and license status."
        ),
    )
    server.add_tool(
        search_couplings,
        name="search_couplings",
        description=(
            "Search COMSOL 6.0 multiphysics couplings by keyword, module, dimension, "
            "or required physics interface."
        ),
    )
    server.add_tool(
        get_api_manifest,
        name="get_api_manifest",
        description=(
            "Retrieve the canonical 28-subsystem COMSOL 6.0 Model API lifecycle manifest, "
            "unsupported_in_60 summary, and paginated physics/coupling ID roster."
        ),
    )
    server.add_tool(
        inspect_interface,
        name="inspect_interface",
        description=(
            "Inspect a COMSOL 6.0 physics or multiphysics coupling interface and evaluate license, "
            "spatial dimension, axisymmetric, and host-physics preconditions."
        ),
    )

    # 2. Model & node introspection tools (2)
    server.add_tool(
        inspect_model,
        name="inspect_model",
        description=(
            "Read-only inspection of a COMSOL 6.0 .mph model tree (components, parameters, "
            "geometries, materials, physics, meshes, studies)."
        ),
    )
    server.add_tool(
        inspect_node,
        name="inspect_node",
        description=(
            "Read-only inspection of a specific model node's properties, allowed values, "
            "selections, and child features."
        ),
    )

    # 3. 6-stage modeling & declarative full-workflow tools (9)
    server.add_tool(
        create_model,
        name="create_model",
        description=(
            "Create a fresh blank COMSOL 6.0 .mph model (0D/1D/2D/3D, optional axisymmetric) "
            "with atomic staging."
        ),
    )
    server.add_tool(
        set_parameters,
        name="set_parameters",
        description="Set global parameters with units on a Copy-on-Write copy of a .mph model.",
    )
    server.add_tool(
        apply_geometry,
        name="apply_geometry",
        description=(
            "Apply 1D/2D/3D geometry primitives, Booleans, named selections, and geometry "
            "build operations on a Copy-on-Write model copy."
        ),
    )
    server.add_tool(
        apply_material,
        name="apply_material",
        description=(
            "Create materials, assign domain selections, and set constitutive properties "
            "on a Copy-on-Write model copy."
        ),
    )
    server.add_tool(
        apply_physics,
        name="apply_physics",
        description=(
            "Add installed COMSOL 6.0 physics interfaces, domain/boundary features, and "
            "multiphysics couplings on a Copy-on-Write model copy."
        ),
    )
    server.add_tool(
        apply_mesh,
        name="apply_mesh",
        description="Configure and build a COMSOL 6.0 mesh sequence on a Copy-on-Write model copy.",
    )
    server.add_tool(
        create_and_run_study,
        name="create_and_run_study",
        description=(
            "Create a study, configure solver tolerances/time steps, and solve under "
            "the cross-process COMSOL 6.0 solver lock."
        ),
    )
    server.add_tool(
        run_workflow,
        name="run_workflow",
        description=(
            "Execute a declarative multi-stage COMSOL 6.0 modeling workflow plan across all 6 stages "
            "with Copy-on-Write, SHA-256 verification, atomic staging, and solver locking."
        ),
    )
    server.add_tool(
        evaluate_results,
        name="evaluate_results",
        description=(
            "Evaluate derived numerical expressions/KPIs on a solved .mph model without mutating it."
        ),
    )

    # 4. Reverse-engineering, offscreen rendering & custom Java / lifecycle tools (8)
    server.add_tool(
        export_to_java,
        name="export_to_java",
        description="Export a COMSOL 6.0 .mph model into readable Java API source (.java).",
    )
    server.add_tool(
        export_image,
        name="export_image",
        description=(
            "Render a PlotGroup to an offscreen PNG image using isolated software graphics (-Dcs.3drend=sw)."
        ),
    )
    server.add_tool(
        execute_java,
        name="execute_java",
        description=(
            "Compile (OpenJDK 11 javac) and execute a custom COMSOL 6.0 Java snippet in an isolated JVM "
            "with CoW, SHA-256 verification, and atomic staging."
        ),
    )
    server.add_tool(
        apply_definitions,
        name="apply_definitions",
        description=(
            "Apply model metadata, history/save_point/method_call/form, unit system, "
            "parameter groups, functions, variables, couplings, coordinate systems, selections, "
            "pairs, common features, probes, mass properties, extra dims, thermodynamics, and views via CoW."
        ),
    )
    server.add_tool(
        manage_study_solver,
        name="manage_study_solver",
        description=(
            "Configure and run studies, solver sequences, parametric/batch sweeps, and "
            "solver events via CoW under the COMSOL 6.0 solver lock."
        ),
    )
    server.add_tool(
        apply_postprocess,
        name="apply_postprocess",
        description=(
            "Create or run datasets, numerical evaluations, tables, evaluation groups, "
            "plot groups, reports/presentations, result params, and data exports via CoW."
        ),
    )
    server.add_tool(
        apply_advanced_apis,
        name="apply_advanced_apis",
        description=(
            "Apply extended COMSOL 6.0 Model APIs: extra_dims, mass_properties, thermodynamics, "
            "reduced_models (ROM), external_interfaces, and low_level_fem via CoW."
        ),
    )
    server.add_tool(
        manage_nodes,
        name="manage_nodes",
        description=(
            "Perform generic Model API node CRUD (remove, set_active, set_label, duplicate, "
            "modify_properties) across all supported COMSOL 6.0 subsystems via CoW."
        ),
    )

    # 5. Resources (7)
    server.resource(
        "comsol://env",
        name="comsol-environment",
        description="Local COMSOL 6.0 installation, toolchain, plugin JARs, and safety contract summary.",
        mime_type="application/json",
    )(get_environment_resource)

    server.resource(
        "comsol://catalog",
        name="comsol-catalog",
        description="Offline plugin.xml summary of installed COMSOL 6.0 physics and coupling IDs.",
        mime_type="application/json",
    )(get_catalog_resource)

    server.resource(
        "comsol://api-manifest",
        name="comsol-api-manifest",
        description="Canonical 28-subsystem COMSOL 6.0 Model API lifecycle manifest (< 50 KB).",
        mime_type="application/json",
    )(get_api_manifest_resource)

    server.resource(
        "comsol://catalog/all",
        name="comsol-catalog-all",
        description=(
            "Ultra-compact tuple roster [id, licensed, is_hidden, is_deprecated, is_replaced] "
            "for all COMSOL 6.0 physics and multiphysics coupling IDs (< 25 KB)."
        ),
        mime_type="application/json",
    )(get_full_catalog_resource)

    model_res_kwargs: dict[str, Any] = {
        "name": "comsol-model-tree",
        "description": "Read-only JSON model tree inspection for a COMSOL 6.0 .mph file.",
        "mime_type": "application/json",
    }
    if resource_security_cls is not None:
        model_res_kwargs["security"] = resource_security_cls(
            reject_absolute_paths=False,
            reject_path_traversal=True,
            reject_null_bytes=True,
        )

    server.resource("comsol://models/{path}", **model_res_kwargs)(get_model_resource)
    if resource_security_cls is not None:
        fullpath_kwargs = dict(model_res_kwargs)
        fullpath_kwargs["name"] = "comsol-model-tree-path"
        server.resource("comsol://models/{+path}", **fullpath_kwargs)(get_model_resource)

    server.resource(
        "comsol://interface/{interface_id}",
        name="comsol-interface-spec",
        description="Complete metadata and precondition evaluation for a COMSOL 6.0 physics or coupling ID.",
        mime_type="application/json",
    )(get_interface_resource)

    # 6. Prompts (1)
    server.prompt(
        name="multiphysics-workflow-sop",
        description=(
            "Standard 6-stage multiphysics COMSOL 6.0 modeling SOP enforcing dynamic catalog discovery, "
            "Copy-on-Write safety, Java 11 compliance, and downsampled evaluation."
        ),
    )(multiphysics_workflow_sop)

    register_core_extensions(server, sys.modules[__name__], _PROFILE, lambda: _bridge)
    return server


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``comsol60-mcp`` and ``python -m comsol60_mcp``."""
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    raw_argv = list(sys.argv[1:]) if argv is None else list(argv)

    parser = argparse.ArgumentParser(
        prog="comsol60-mcp",
        description="Run the AI-ready COMSOL Multiphysics 6.0 MCP server.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default="INFO",
        help="Logging level emitted strictly to stderr (default: INFO)",
    )
    args = parser.parse_args(raw_argv)

    server = create_server(log_level=args.log_level)
    logger = configure_stderr_logging(args.log_level)
    logger.info("Starting COMSOL Multiphysics 6.0 MCP server (transport=%s)", args.transport)
    server.run(transport=args.transport)
    return 0


__all__ = [
    "SERVER_INSTRUCTIONS",
    "create_server",
    "main",
]
