"""Exercise both SDK registration paths with strict local doubles and no transport."""

import inspect
import sys
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from hydro_disturb_bench.mcp import server

TOOLS = {
    "submit_solve",
    "get_job_status",
    "list_jobs",
    "list_checkpoints",
    "read_checkpoint_series",
    "read_restart_trial_series",
    "estimate_restart_timescale",
    "assess_mesh_convergence",
    "assess_restart_accuracy",
    "assess_solver_repeatability",
    "assess_time_step_convergence",
    "compare_solver_runs",
    "read_response_chunk",
    "cancel_job",
    "resume_job",
    "inspect_environment",
    "discover_catalog",
    "search_physics",
    "search_couplings",
    "get_api_manifest",
    "inspect_interface",
    "inspect_model",
    "inspect_node",
    "create_model",
    "set_parameters",
    "apply_geometry",
    "apply_material",
    "apply_physics",
    "apply_mesh",
    "create_and_run_study",
    "run_workflow",
    "evaluate_results",
    "export_to_java",
    "export_image",
    "execute_java",
    "apply_definitions",
    "manage_study_solver",
    "apply_postprocess",
    "apply_advanced_apis",
    "manage_nodes",
    "prepare_hpc_bundle",
    "export_field_binary",
    "audit_cfd_guardrails",
    "evaluate_tier1_gate",
    "detect_limit_cycle_onset",
    "watch_solver_log",
    "get_dashboard_snapshot",
}


@dataclass(frozen=True)
class _Security:
    reject_absolute_paths: bool
    reject_path_traversal: bool
    reject_null_bytes: bool


class _FastMCP:
    """The legacy constructor and resource decorator reject newer keyword arguments."""

    def __init__(self, name, *, instructions, log_level):
        assert name == "comsol-multiphysics"
        assert instructions == server.SERVER_INSTRUCTIONS and log_level == "INFO"
        self.tools = {}
        self.resources = {}
        self.prompts = {}

    def add_tool(self, fn, *, name, description):
        assert name not in self.tools and description.strip()
        self.tools[name] = fn

    def resource(self, uri, *, name, description, mime_type):
        expected_mime = (
            "text/html;profile=mcp-app"
            if uri == "ui://comsol-mcp/dashboard"
            else "application/json"
        )
        assert mime_type == expected_mime and name and description

        def register(fn):
            assert uri not in self.resources
            self.resources[uri] = fn
            return fn

        return register

    def prompt(self, *, name, description):
        assert description
        return lambda fn: self.prompts.setdefault(name, fn)


class _MCPServer(_FastMCP):
    def __init__(self, name, *, instructions, log_level, version):
        super().__init__(name, instructions=instructions, log_level=log_level)
        assert version == server.SERVER_VERSION
        self.security = {}

    def resource(self, uri, *, name, description, mime_type, security=None):
        if security is not None:
            self.security[uri] = security
        return super().resource(uri, name=name, description=description, mime_type=mime_type)


@pytest.mark.parametrize("sdk", ["modern", "modern_without_security", "legacy"])
def test_registration_across_optional_sdk_versions(monkeypatch, sdk):
    """Test the actual import selection, including fallback when only FastMCP exists."""
    modern = sdk != "legacy"
    secured = sdk == "modern"
    monkeypatch.setitem(
        sys.modules,
        "mcp.server.mcpserver",
        SimpleNamespace(MCPServer=_MCPServer) if modern else None,
    )
    monkeypatch.setitem(
        sys.modules,
        "mcp.server.mcpserver.resources",
        SimpleNamespace(ResourceSecurity=_Security) if secured else None,
    )
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", SimpleNamespace(FastMCP=_FastMCP))
    monkeypatch.setattr(server, "configure_stderr_logging", lambda level: None)
    registry = server.create_server()
    assert type(registry) is (_MCPServer if modern else _FastMCP)
    assert registry.tools.keys() == TOOLS
    scale = inspect.signature(registry.tools["estimate_restart_timescale"]).parameters
    assert list(scale) == ["job_id", "checkpoint_index", "field_names", "timeout_sec"]
    assert scale["timeout_sec"].default == 120
    assert "estimate_restart_timescale" in server.SERVER_INSTRUCTIONS
    trial = inspect.signature(registry.tools["read_restart_trial_series"]).parameters
    assert list(trial) == ["job_id", "stage_index", "trial_index", "metric_name", "offset", "limit"]
    assert trial["offset"].default == 0 and trial["limit"].default == 100
    assert "read_restart_trial_series" in server.SERVER_INSTRUCTIONS
    for name in TOOLS:
        assert registry.tools[name] is getattr(server, name)
    series = inspect.signature(registry.tools["read_checkpoint_series"]).parameters
    assert list(series) == ["job_id", "checkpoint_index", "metric_name", "offset", "limit"]
    assert series["offset"].default == 0 and series["limit"].default == 100
    convergence = inspect.signature(registry.tools["assess_time_step_convergence"]).parameters
    assert list(convergence) == ["job_ids", "metric_name", "max_abs_change", "max_first_new_change"]
    assert convergence["max_first_new_change"].default is None
    mesh = inspect.signature(registry.tools["assess_mesh_convergence"]).parameters
    assert list(mesh) == [
        "job_ids",
        "metric_name",
        "component_tag",
        "mesh_tag",
        "max_abs_change",
        "max_first_new_change",
        "max_change_fraction_of_peak",
    ]
    assert (
        mesh["max_first_new_change"].default is mesh["max_change_fraction_of_peak"].default is None
    )
    accuracy = inspect.signature(registry.tools["assess_restart_accuracy"]).parameters
    assert list(accuracy) == [
        "job_ids",
        "metric_name",
        "max_abs_error",
        "max_first_new_error",
        "max_seam_gap",
    ]
    assert accuracy["max_first_new_error"].default is inspect.Parameter.empty
    assert accuracy["max_seam_gap"].default is None
    pair = inspect.signature(registry.tools["compare_solver_runs"]).parameters
    assert list(pair) == [
        "left_job_id",
        "right_job_id",
        "metric_name",
        "max_abs_error",
        "max_first_new_error",
    ]
    assert pair["max_first_new_error"].default is None
    repeat = inspect.signature(registry.tools["assess_solver_repeatability"]).parameters
    assert list(repeat) == ["job_ids", "metric_name", "max_abs_error", "max_first_new_error"]
    assert repeat["max_first_new_error"].default is None
    for name in ("submit_solve", "resume_job"):
        parameters = inspect.signature(registry.tools[name]).parameters
        assert {"bdf_restart_refinement", "bdf_restart_window_s"} <= parameters.keys()
        assert parameters["bdf_restart_candidates"].default is None
        assert parameters["preflight_only"].default is False
    submit = inspect.signature(registry.tools["submit_solve"]).parameters
    assert submit["model_check"].default == "off"
    assert submit["quality_checks"].default is None
    assert submit["solver_cores"].default is None
    assert submit["checkpoint_times_s"].default is None
    ntol = "bdf_segregated_tolerance_factor"
    jacobian = "bdf_segregated_jacobian_update"
    gpu_controls = [
        "gpu_ids", "use_multiple_gpus", "hybrid_compute", "hybrid_memory_mode",
        "gpu_memory_fraction", "precision",
    ]
    assert list(submit)[-14:] == [
        "checkpoint_times_s",
        ntol,
        jacobian,
        "restart_probe_fields",
        "bdf_startup_sampling",
        "bdf_fixed_order",
        "restart_field_limits",
        "restart_history_field",
        *gpu_controls,
    ]
    assert all(submit[key].default is None for key in gpu_controls)
    assert submit["restart_history_field"].default is None
    assert submit["restart_field_limits"].default is None
    assert submit["bdf_fixed_order"].default is None
    assert submit["bdf_startup_sampling"].default is None
    assert submit["restart_probe_fields"].default is None
    assert submit[ntol].default is None and submit[jacobian].default is None
    resume = inspect.signature(registry.tools["resume_job"]).parameters
    assert set(gpu_controls).isdisjoint(resume)
    assert "restart_probe_fields" not in resume
    assert "bdf_startup_sampling" not in resume
    assert "bdf_fixed_order" not in resume
    assert "restart_field_limits" not in resume
    assert "restart_history_field" not in resume
    assert {ntol, jacobian, "checkpoint_times_s", "solver_cores"}.isdisjoint(resume)

    assert registry.prompts["multiphysics-workflow-sop"] is server.multiphysics_workflow_sop
    assert {
        "comsol://env",
        "comsol://catalog",
        "comsol://catalog/all",
        "comsol://api-manifest",
        "comsol://interface/{interface_id}",
        "ui://comsol-mcp/dashboard",
    } <= registry.resources.keys()
    assert callable(registry.resources["ui://comsol-mcp/dashboard"])
    basic, expanded = "comsol://models/{path}", "comsol://models/{+path}"
    assert registry.resources[basic] is server.get_model_resource
    assert (expanded in registry.resources) == secured
    if secured:
        assert registry.resources[expanded] is server.get_model_resource
        assert registry.security == {uri: _Security(False, True, True) for uri in (basic, expanded)}
    elif modern:
        assert not registry.security
