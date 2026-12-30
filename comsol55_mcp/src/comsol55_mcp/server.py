"""AI-ready FastMCP / MCPServer entrypoint for COMSOL Multiphysics 5.5."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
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
    "The 'mcp' dependency is required to run the COMSOL 5.5 MCP server. "
    "Install it with: pip install -e ."
)

SERVER_INSTRUCTIONS = (
    "COMSOL Multiphysics 5.5 MCP Server (`comsol-multiphysics-55`). "
    "Follow next_offset until null for jobs, checkpoints and metric series. "
    "Use read_checkpoint_series with a checkpoint index from list_checkpoints and a metric_name "
    "from quality_checks to read verified transient values. For stopped jobs, use read_restart_trial_series "
    "to inspect rejected reference errors in failed_restart_trials separately from accepted checkpoints. "
    "Use estimate_restart_timescale for a read-only COMSOL 5.5 inspection of selected checkpoint field "
    "derivatives. For _full_response use read_response_chunk on this connection. "
    "Use assess_time_step_convergence, assess_mesh_convergence, compare_solver_runs, "
    "assess_solver_repeatability, and assess_restart_accuracy to verify convergence, repeatability, and "
    "restart accuracy across completed jobs. "
    "For long solves use submit_solve, list_jobs, get_job_status, list_checkpoints, cancel_job and resume_job. "
    "Preview submit_solve or resume_job with preflight_only=True and check preflight.ready. "
    "Use memory_profile for comparable measured peaks. license_check='entitlement' checks coverage "
    "and 'checkout' tests a temporary seat. Both launch a local JVM even on previews. "
    "Inspect recovery and job_diagnosis on failure before explicitly resuming. "
    "For transient BDF accuracy, compare restarted segments with a continuous run at the same "
    "bdf_steps_per_interval. To gate each restart, supply reference_job_id of a continuous "
    "job and max_abs_error in matching quality_checks, optionally max_first_new_error. "
    "Discover exact installed modules, physics interfaces, multiphysics couplings, and COMSOL 5.5 lifecycle "
    "subsystems via inspect_environment / discover_catalog / search_physics / search_couplings / "
    "get_api_manifest / inspect_interface; "
    "inspect existing models with inspect_model / inspect_node; "
    "build and solve across all Model API lifecycle stages (apply_definitions, apply_geometry, "
    "set_parameters, apply_material, apply_physics, apply_mesh, create_and_run_study, "
    "manage_study_solver, apply_postprocess, apply_advanced_apis, manage_nodes, run_workflow) with strict "
    "Copy-on-Write (CoW), SHA-256 verification, atomic staging, and cross-process solver locking; "
    "and render offscreen PNGs via export_image or reverse-engineer/extend via export_to_java / execute_java "
    "(Java 7 -1.7 syntax; 6.4-only APIs fail closed with API_UNSUPPORTED)."
)


_load_mcp_server_class = load_mcp_server_class


def create_server(*, log_level: str = "INFO") -> Any:
    """Create and configure the COMSOL Multiphysics 5.5 MCP server instance."""
    server, resource_security_cls = create_mcp_instance(
        "comsol-multiphysics-55",
        server_version=SERVER_VERSION,
        instructions=SERVER_INSTRUCTIONS,
        log_level=log_level,
        logger_name=_PROFILE.logger_name,
        configure_logging_fn=configure_stderr_logging,
    )

    # 1. Job, series-analysis, chunked-response & environment/catalog discovery tools (21)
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
            "Inspect the loaded MCP build, COMSOL 5.5 root/toolchain (JRE 8 + JDT -1.7), "
            "licensed products, plugin JARs, catalog counts, and 6.4 diff summary. "
            "Use use_runtime=false to check without starting COMSOL."
        ),
    )
    server.add_tool(
        discover_catalog,
        name="discover_catalog",
        description=(
            "Discover installed COMSOL 5.5 physics interfaces, multiphysics couplings, "
            "and license availability."
        ),
    )
    server.add_tool(
        search_physics,
        name="search_physics",
        description=(
            "Search COMSOL 5.5 physics interfaces by keyword, module, spatial dimension (0-3), "
            "and license status."
        ),
    )
    server.add_tool(
        search_couplings,
        name="search_couplings",
        description=(
            "Search COMSOL 5.5 multiphysics couplings by keyword, module, dimension, "
            "or required physics interface."
        ),
    )
    server.add_tool(
        get_api_manifest,
        name="get_api_manifest",
        description=(
            "Retrieve the canonical COMSOL 5.5 Model API lifecycle subsystem manifest, "
            "unsupported_in_55 summary, and paginated physics/coupling ID roster."
        ),
    )
    server.add_tool(
        inspect_interface,
        name="inspect_interface",
        description=(
            "Inspect a COMSOL 5.5 physics or multiphysics coupling interface and evaluate license, "
            "spatial dimension, axisymmetric, and host-physics preconditions."
        ),
    )

    # 2. Model & node introspection tools (2)
    server.add_tool(
        inspect_model,
        name="inspect_model",
        description=(
            "Read-only inspection of a COMSOL 5.5 .mph model tree (components, parameters, "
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
            "Create a fresh blank COMSOL 5.5 .mph model (0D/1D/2D/3D, optional axisymmetric) "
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
            "Add installed COMSOL 5.5 physics interfaces, domain/boundary features, and "
            "multiphysics couplings on a Copy-on-Write model copy."
        ),
    )
    server.add_tool(
        apply_mesh,
        name="apply_mesh",
        description="Configure and build a COMSOL 5.5 mesh sequence on a Copy-on-Write model copy.",
    )
    server.add_tool(
        create_and_run_study,
        name="create_and_run_study",
        description=(
            "Create a study, configure solver tolerances/time steps, and solve under "
            "the cross-process COMSOL 5.5 solver lock."
        ),
    )
    server.add_tool(
        run_workflow,
        name="run_workflow",
        description=(
            "Execute a declarative multi-stage COMSOL 5.5 modeling workflow plan across all 6 stages "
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
        description="Export a COMSOL 5.5 .mph model into readable Java API source (.java).",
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
            "Compile (JDT -1.7) and execute a custom COMSOL 5.5 Java 7 snippet in an isolated JVM "
            "with CoW, SHA-256 verification, and atomic staging."
        ),
    )
    server.add_tool(
        apply_definitions,
        name="apply_definitions",
        description=(
            "Apply model metadata, history/save_point/method_call/form, unit system, "
            "parameter groups, functions, variables, couplings, coordinate systems, selections, "
            "pairs, common features, probes, mass properties, extra dims, and views via CoW."
        ),
    )
    server.add_tool(
        manage_study_solver,
        name="manage_study_solver",
        description=(
            "Configure and run studies, solver sequences, parametric/batch sweeps, and "
            "solver events via CoW under the COMSOL 5.5 solver lock."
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
            "Apply extended COMSOL 5.5 Model APIs: extra_dims, mass_properties, "
            "reduced_models (ROM), and low_level_fem (frame/shape/field/weak/constr/ode/init/"
            "coeff/intRule/elem/elementSet/bem/group/opt) via CoW."
        ),
    )
    server.add_tool(
        manage_nodes,
        name="manage_nodes",
        description=(
            "Perform generic Model API node CRUD (remove, set_active, set_label, duplicate, "
            "modify_properties) across supported COMSOL 5.5 subsystems via CoW."
        ),
    )

    # 5. Resources (7)
    server.resource(
        "comsol://env",
        name="comsol-environment",
        description="Local COMSOL 5.5 installation, toolchain, plugin JARs, and safety contract summary.",
        mime_type="application/json",
    )(get_environment_resource)

    server.resource(
        "comsol://catalog",
        name="comsol-catalog",
        description="Offline plugin.xml summary of installed COMSOL 5.5 physics and coupling IDs.",
        mime_type="application/json",
    )(get_catalog_resource)

    server.resource(
        "comsol://api-manifest",
        name="comsol-api-manifest",
        description="Canonical COMSOL 5.5 Model API lifecycle subsystem manifest (< 50 KB).",
        mime_type="application/json",
    )(get_api_manifest_resource)

    server.resource(
        "comsol://catalog/all",
        name="comsol-catalog-all",
        description=(
            "Ultra-compact tuple roster [id, licensed, is_hidden, is_deprecated, is_replaced] "
            "for all COMSOL 5.5 physics and multiphysics coupling IDs (< 25 KB)."
        ),
        mime_type="application/json",
    )(get_full_catalog_resource)

    model_res_kwargs: dict[str, Any] = {
        "name": "comsol-model-tree",
        "description": "Read-only JSON model tree inspection for a COMSOL 5.5 .mph file.",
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
        description="Complete metadata and precondition evaluation for a COMSOL 5.5 physics or coupling ID.",
        mime_type="application/json",
    )(get_interface_resource)

    # 6. Prompts (1)
    server.prompt(
        name="multiphysics-workflow-sop",
        description=(
            "Standard 6-stage multiphysics COMSOL 5.5 modeling SOP enforcing dynamic catalog discovery, "
            "Copy-on-Write safety, Java 7 compliance, and downsampled evaluation."
        ),
    )(multiphysics_workflow_sop)

    register_core_extensions(server, sys.modules[__name__], _PROFILE, lambda: _bridge)
    return server


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``comsol55-mcp`` and ``python -m comsol55_mcp``."""
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    raw_argv = list(sys.argv[1:]) if argv is None else list(argv)

    parser = argparse.ArgumentParser(
        prog="comsol55-mcp",
        description="Run the AI-ready COMSOL Multiphysics 5.5 MCP server.",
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
    logger.info("Starting COMSOL Multiphysics 5.5 MCP server (transport=%s)", args.transport)
    server.run(transport=args.transport)
    return 0


__all__ = [
    "SERVER_INSTRUCTIONS",
    "create_server",
    "main",
]
