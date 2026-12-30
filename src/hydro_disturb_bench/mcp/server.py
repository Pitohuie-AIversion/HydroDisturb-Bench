"""AI-ready FastMCP / MCPServer entrypoint for COMSOL Multiphysics."""

from __future__ import annotations

import argparse
import inspect
import sys
from pathlib import Path
from typing import Any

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
    "The optional 'mcp' dependency is required to run the COMSOL MCP server. "
    "Install it with: pip install -e \".[mcp]\" or uv sync --extra mcp"
)

SERVER_INSTRUCTIONS = (
    "Follow next_offset until null for jobs, checkpoints and metric series. "
    "Use read_checkpoint_series with a checkpoint index from list_checkpoints and a metric_name "
    "from quality_checks to read verified transient values. For stopped jobs, use read_restart_trial_series "
    "to inspect rejected reference errors in failed_restart_trials separately from accepted checkpoints. "
    "Use estimate_restart_timescale "
    "for a read-only COMSOL inspection of selected checkpoint field derivatives. "
    "Its candidate requires a reference-checked trial. For _full_response use "
    "read_response_chunk on this connection. For manual BDF use bdf_fixed_step_s on an aligned grid. "
    "Set bdf_fixed_order=1 for all-first-order runs or keep BDF2 (default). Match reference orders. "
    "Use bdf_startup_sampling with steps and after_s on both the continuous and segmented runs "
    "to observe every step immediately after the original boundaries. "
    "Use assess_time_step_convergence with 3 to 8 completed job IDs ordered from coarse to fine. "
    "Set max_abs_change for all frames and optionally max_first_new_change for first new frames. "
    "The assessment checks the last two refinements. "
    "For mesh sensitivity call assess_mesh_convergence with 3 to 8 jobs at matching BDF settings, "
    "component_tag and mesh_tag. Missing source inspections open COMSOL without solving. "
    "Use compare_solver_runs for two completed jobs at identical BDF settings, including "
    "CPU and cuDSS or repeats on one backend. Check within_tolerance and first_violation. "
    "Use assess_solver_repeatability for 2 to 8 matching jobs with at least two per backend. "
    "It reports within-backend spreads and cross-backend differences and gaps at saved frames. "
    "Use assess_restart_accuracy for 1 to 8 completed restart jobs on a common output grid. "
    "It checks all frames and the first new frame after each restart against each job's own "
    "continuous reference, with an optional max_seam_gap check, without starting COMSOL. "
    "Fixed replay recomputes prefixes and supports a continuous reference. Bounded automatic replay "
    "also checks every saved frame. Check physics preflight "
    "for dynamic_subgrid_restart_risk before relying on restarted pressure. "
    "For fixed BDF1 restarts with skip_repeated_bdf_init, restart_history_field (e.g. duct.spf.dt2Inv_u) "
    "carries the dynamic subgrid time scale and requires zero jump at each shared frame. "
    "Use restart_field_limits for hard limits on shared-frame value or derivative jumps. "
    "For long solves use submit_solve, list_jobs, get_job_status, cancel_job and resume_job. "
    "For transient jobs choose checkpoint_every or list strictly increasing interior output "
    "times in checkpoint_times_s. "
    "Preview submit_solve or resume_job with preflight_only=True and check preflight.ready. "
    "For stationary_batches, max_batch_change in quality_checks gates the last two outputs. "
    "Use remaining_stationary_batches on resume_job to adjust unfinished batches. "
    "Preview continue_restart_trials=True to reuse verified rejections under the same restart policy. "
    "For exhausted trials preview extend_restart_search with one recovery.restart_search_extensions option. "
    "For optional field jumps at real restarts, set restart_probe_fields on submit_solve and "
    "inspect restart_field_diagnostics on checkpoints and rejected trials. "
    "Use memory_profile for comparable measured peaks. license_check='entitlement' checks coverage "
    "and 'checkout' tests a temporary seat. Both launch a local JVM even on previews. "
    "Inspect recovery and job_diagnosis on failure before explicitly resuming. "
    "submit_solve accepts solver_backend='cpu', 'cudss', or 'auto'. The local CUDA/cuDSS preflight "
    "fails closed for explicit cudss and selects CPU with a warning for auto when cuDSS is unavailable. "
    "Use model_check='structure' to check selected Direct nodes. Resume keeps the chosen backend. "
    "With explicit cudss, use gpu_ids (CUDA-visible indices), use_multiple_gpus, hybrid_compute, "
    "hybrid_memory_mode and gpu_memory_fraction (auto mode only). Inspect gpu_options on checkpoints. "
    "Optional solver_cores pins CPU count per solver JVM with mandatory native log verification. "
    "Use identical core settings for reference and comparison jobs. "
    "Use min_free_gpu_memory_bytes or gpu_memory_profile to require measured free CUDA memory. "
    "For a continuous CPU versus cuDSS check, set reference_mode='backend' with the opposite "
    "reference_job_id, matching time controls and max_abs_error. Use an explicit backend. "
    "For transient BDF accuracy, compare restarted segments with a continuous run at the same "
    "bdf_steps_per_interval and effective initial_step_s. Pin bdf_initial_step_s when changing "
    "the time horizon. Optionally pin bdf_relative_tolerance (0 < rtol < 1) identically for "
    "all compared runs. Use bdf_segregated_tolerance_factor for a positive ntolfact on a single "
    "active tolerance-controlled Segregated group. bdf_segregated_jacobian_update pins subjtech "
    "on all active steps of a single Segregated group. Omit to retain model settings. "
    "To gate each restart, supply reference_job_id "
    "of a continuous job and max_abs_error in matching quality_checks, optionally max_first_new_error. "
    "With that cap, bdf_restart_refinement locally reduces the "
    "maximum step after restart. Set bdf_restart_window_s to keep its duration fixed in seconds. "
    "Use restart_variables_interval_factor to scale the original first gap before startup sampling, or "
    "restart_variables_interval_factors for one scale per pending restart. "
    "Set bdf_restart_candidates=[{by_restart: [list1, list2, ...]}] for separate trial lists. "
    "After Variables-only candidates, optionally bisect_first_new_error or "
    "interpolate_first_new_error between opposite signs "
    "or minimize_restart_error across both positive error limits. Check accepted_trial for the winner. "
    "A bdf_restart_candidates trial can set restart_variables_timestep_s independently "
    "of the BDF step for reference-checked restart initialization. "
    "For short cases transient_mode='replay' recomputes cumulative "
    "prefixes on the full time grid at extra cost and accepts the same optional BDF limits. "
    "Universal full-physics, full-workflow COMSOL Multiphysics MCP server. "
    "Discover exact installed modules, physics interfaces, multiphysics couplings, and lifecycle "
    "subsystems via inspect_environment / discover_catalog / search_physics / search_couplings / "
    "get_api_manifest / inspect_interface; "
    "inspect existing models with inspect_model / inspect_node; "
    "build and solve across all Model API lifecycle stages (apply_definitions, apply_geometry, "
    "set_parameters, apply_material, apply_physics, apply_mesh, create_and_run_study, "
    "manage_study_solver, apply_postprocess, apply_advanced_apis, manage_nodes, run_workflow) with strict "
    "Copy-on-Write (CoW), SHA-256 verification, atomic staging, and cross-process solver locking; "
    "and render offscreen PNGs via export_image or reverse-engineer/extend via export_to_java / execute_java."
)


def _load_mcp_server_class() -> tuple[type[Any], Any]:
    """Import ``MCPServer`` (mcp>=2) or ``FastMCP`` (mcp<2), raising RuntimeError if absent."""
    try:
        from mcp.server.mcpserver import MCPServer

        try:
            from mcp.server.mcpserver.resources import ResourceSecurity
        except ImportError:
            ResourceSecurity = None
        return MCPServer, ResourceSecurity
    except ImportError as primary_exc:
        try:
            from mcp.server.fastmcp import FastMCP

            return FastMCP, None
        except ImportError as fallback_exc:
            raise RuntimeError(_INSTALL_HINT) from (fallback_exc or primary_exc)


def create_server(*, log_level: str = "INFO") -> Any:
    """Create and configure the COMSOL Multiphysics MCP server instance."""
    server_cls, resource_security_cls = _load_mcp_server_class()
    configure_stderr_logging(log_level)

    # The legacy FastMCP constructor does not accept a version argument.
    options = {"version": SERVER_VERSION} if "version" in inspect.signature(server_cls).parameters else {}
    server = server_cls(
        "comsol-multiphysics",
        instructions=SERVER_INSTRUCTIONS,
        log_level=log_level.upper(),
        **options,
    )
    # Re-verify zero stdout logging handlers after MCPServer initializes its logger
    configure_stderr_logging(log_level)

    # Background solves, checkpoint reads and paginated responses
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

    # 1. Environment & dynamic catalog discovery tools
    server.add_tool(
        inspect_environment,
        name="inspect_environment",
        description=(
            "Inspect the loaded MCP build, restart_required, solve parameters, host, local COMSOL "
            "installation, licensed products, plugin JARs and catalog counts. Use use_runtime=false "
            "to check the connection without starting COMSOL."
        ),
    )
    server.add_tool(
        discover_catalog,
        name="discover_catalog",
        description=(
            "Discover installed COMSOL physics interfaces, multiphysics couplings, "
            "and license availability."
        ),
    )
    server.add_tool(
        search_physics,
        name="search_physics",
        description=(
            "Search COMSOL physics interfaces by keyword, module, spatial dimension (0-3), "
            "and license status."
        ),
    )
    server.add_tool(
        search_couplings,
        name="search_couplings",
        description=(
            "Search COMSOL multiphysics couplings by keyword, module, dimension, "
            "or required physics interface."
        ),
    )
    server.add_tool(
        get_api_manifest,
        name="get_api_manifest",
        description=(
            "Retrieve the canonical COMSOL Model API lifecycle subsystem manifest "
            "and paginated physics/coupling ID roster."
        ),
    )
    server.add_tool(
        inspect_interface,
        name="inspect_interface",
        description=(
            "Inspect a physics or multiphysics coupling interface and evaluate license, "
            "spatial dimension, axisymmetric, and host-physics preconditions."
        ),
    )

    # 2. Model & node introspection tools (read-only)
    server.add_tool(
        inspect_model,
        name="inspect_model",
        description=(
            "Read-only inspection of a COMSOL .mph model tree (components, parameters, "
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

    # 3. 6-stage modeling & declarative full-workflow tools (CoW + SHA-256 + staging)
    server.add_tool(
        create_model,
        name="create_model",
        description=(
            "Create a fresh blank COMSOL .mph model (0D/1D/2D/3D, optional axisymmetric) "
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
            "Add any installed COMSOL physics interfaces, domain/boundary features, and "
            "multiphysics couplings on a Copy-on-Write model copy."
        ),
    )
    server.add_tool(
        apply_mesh,
        name="apply_mesh",
        description="Configure and build a COMSOL mesh sequence on a Copy-on-Write model copy.",
    )
    server.add_tool(
        create_and_run_study,
        name="create_and_run_study",
        description=(
            "Create a study, configure solver tolerances/time steps, and solve under "
            "the cross-process COMSOL license lock."
        ),
    )
    server.add_tool(
        run_workflow,
        name="run_workflow",
        description=(
            "Execute a declarative multi-stage COMSOL modeling workflow plan across all 6 stages "
            "with Copy-on-Write, SHA-256 verification, atomic staging, and license locking."
        ),
    )
    server.add_tool(
        evaluate_results,
        name="evaluate_results",
        description=(
            "Evaluate derived numerical expressions/KPIs on a solved .mph model without mutating it."
        ),
    )

    # 4. Reverse-engineering, offscreen rendering & custom Java escape-hatch tools
    server.add_tool(
        export_to_java,
        name="export_to_java",
        description="Export a COMSOL .mph model into readable Java API source (.java).",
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
            "Compile and execute a custom COMSOL Java snippet in an isolated JVM with CoW, "
            "SHA-256 verification, and atomic staging."
        ),
    )
    server.add_tool(
        apply_definitions,
        name="apply_definitions",
        description=(
            "Apply model metadata, history/save_point/envmap/method_call/form, unit system, "
            "parameter groups, functions, variables, couplings, coordinate systems, selections, "
            "pairs, common features, probes, mass properties, extra dims, thermodynamics, and views via CoW."
        ),
    )
    server.add_tool(
        manage_study_solver,
        name="manage_study_solver",
        description=(
            "Configure and run studies, solver sequences, parametric/batch sweeps, and "
            "solver events via CoW under the COMSOL solver lock."
        ),
    )
    server.add_tool(
        apply_postprocess,
        name="apply_postprocess",
        description=(
            "Create or run datasets, numerical evaluations, tables, evaluation groups, "
            "plot groups, reports/presentations, color tables, result params, configurations, "
            "and data exports via CoW."
        ),
    )
    server.add_tool(
        apply_advanced_apis,
        name="apply_advanced_apis",
        description=(
            "Apply extended COMSOL 6.4 Model APIs: extra_dims, mass_properties, thermodynamics, "
            "reduced_models (ROM), external_interfaces, and low_level_fem (frame/shape/field/weak/"
            "constr/ode/init/coeff/intRule/elem/elementSet/bem/group/opt) via CoW."
        ),
    )
    server.add_tool(
        manage_nodes,
        name="manage_nodes",
        description=(
            "Perform generic Model API node CRUD (remove, set_active, set_label, duplicate, "
            "modify_properties) across all subsystems via CoW."
        ),
    )

    # 5. Resources
    server.resource(
        "comsol://env",
        name="comsol-environment",
        description="Local COMSOL installation, plugin JARs, and safety contract summary.",
        mime_type="application/json",
    )(get_environment_resource)

    server.resource(
        "comsol://catalog",
        name="comsol-catalog",
        description="Offline plugin.xml summary of installed COMSOL physics and coupling IDs.",
        mime_type="application/json",
    )(get_catalog_resource)

    server.resource(
        "comsol://api-manifest",
        name="comsol-api-manifest",
        description="Canonical COMSOL Model API lifecycle subsystem manifest (< 50 KB).",
        mime_type="application/json",
    )(get_api_manifest_resource)

    server.resource(
        "comsol://catalog/all",
        name="comsol-catalog-all",
        description=(
            "Ultra-compact tuple roster [id, licensed, is_hidden, is_deprecated, is_replaced] "
            "for all COMSOL physics and multiphysics coupling IDs (< 25 KB)."
        ),
        mime_type="application/json",
    )(get_full_catalog_resource)

    model_res_kwargs: dict[str, Any] = {
        "name": "comsol-model-tree",
        "description": "Read-only JSON model tree inspection for a COMSOL .mph file.",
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
        # Also support multi-segment unencoded paths (e.g. comsol://models/dir/model.mph)
        fullpath_kwargs = dict(model_res_kwargs)
        fullpath_kwargs["name"] = "comsol-model-tree-path"
        server.resource("comsol://models/{+path}", **fullpath_kwargs)(get_model_resource)

    server.resource(
        "comsol://interface/{interface_id}",
        name="comsol-interface-spec",
        description="Complete metadata and precondition evaluation for a COMSOL physics or coupling ID.",
        mime_type="application/json",
    )(get_interface_resource)

    # 6. Prompts
    server.prompt(
        name="multiphysics-workflow-sop",
        description=(
            "Standard 6-stage multiphysics COMSOL modeling SOP enforcing dynamic catalog discovery, "
            "Copy-on-Write safety, and downsampled evaluation."
        ),
    )(multiphysics_workflow_sop)

    return server


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``comsol-mcp`` and ``hydrobench comsol-mcp``."""
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    if argv is None:
        raw_argv = list(sys.argv[1:])
        # When invoked via `hydrobench comsol-mcp`, skip the parent subcommand token
        if raw_argv and raw_argv[0] == "comsol-mcp" and not Path(sys.argv[0]).name.startswith(
            "comsol-mcp"
        ):
            raw_argv = raw_argv[1:]
    else:
        raw_argv = list(argv)

    parser = argparse.ArgumentParser(
        prog="comsol-mcp",
        description="Run the AI-ready COMSOL Multiphysics MCP server.",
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
    logger.info("Starting COMSOL Multiphysics MCP server (transport=%s)", args.transport)
    server.run(transport=args.transport)
    return 0


__all__ = [
    "SERVER_INSTRUCTIONS",
    "create_server",
    "main",
]
