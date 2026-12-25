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
        assert mime_type == "application/json" and name and description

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
    for name in TOOLS:
        assert registry.tools[name] is getattr(server, name)
    for name in ("submit_solve", "resume_job"):
        parameters = inspect.signature(registry.tools[name]).parameters
        assert {"bdf_restart_refinement", "bdf_restart_window_s"} <= parameters.keys()
        assert parameters["bdf_restart_candidates"].default is None
        assert parameters["preflight_only"].default is False
    submit = inspect.signature(registry.tools["submit_solve"]).parameters
    assert submit["model_check"].default == "off"
    assert submit["quality_checks"].default is None

    assert registry.prompts["multiphysics-workflow-sop"] is server.multiphysics_workflow_sop
    assert {
        "comsol://env",
        "comsol://catalog",
        "comsol://catalog/all",
        "comsol://api-manifest",
        "comsol://interface/{interface_id}",
    } <= registry.resources.keys()
    basic, expanded = "comsol://models/{path}", "comsol://models/{+path}"
    assert registry.resources[basic] is server.get_model_resource
    assert (expanded in registry.resources) == secured
    if secured:
        assert registry.resources[expanded] is server.get_model_resource
        assert registry.security == {uri: _Security(False, True, True) for uri in (basic, expanded)}
    elif modern:
        assert not registry.security
