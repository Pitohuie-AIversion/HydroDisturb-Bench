"""MCP Resources and Prompt Templates for COMSOL Multiphysics 6.0."""

from __future__ import annotations

import comsol_mcp_core.resources as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE

from . import tools_catalog as _tools_catalog
from .tools_catalog import discover_catalog, inspect_environment
from .tools_workflow import inspect_model


def get_environment_resource() -> str:
    """Read local COMSOL 6.0 installation, plugin JARs, and safety contract status."""
    return _core.get_environment_resource_impl(inspect_environment)


def get_catalog_resource() -> str:
    """Read a context-bounded summary of installed COMSOL 6.0 physics and coupling IDs."""
    return _core.get_catalog_resource_impl(discover_catalog)


def get_api_manifest_resource() -> str:
    """Read the canonical COMSOL 6.0 Model API subsystem manifest (< 50 KB)."""
    return _core.get_api_manifest_resource_impl(_tools_catalog.get_api_manifest)


def get_full_catalog_resource() -> str:
    """Read ultra-compact [id, licensed, is_hidden, is_deprecated, is_replaced] tuples (< 25 KB)."""
    return _core.get_full_catalog_resource_impl(
        _tools_catalog.discover_comsol_catalog,
        license_metadata_fn=_tools_catalog._license_metadata,
    )


def get_interface_resource(interface_id: str) -> str:
    """Read complete metadata and precondition diagnostics for a single physics or coupling ID."""
    return _core.get_interface_resource_impl(interface_id, _tools_catalog.inspect_interface)


def get_model_resource(path: str) -> str:
    """Read a COMSOL 6.0 .mph model hierarchy safely as a read-only JSON resource."""
    return _core.get_model_resource_impl(path, inspect_model)


SOP_MULTIPHYSICS_WORKFLOW = _core.build_sop_workflow_prompt("general", profile=_PROFILE).split("\n\n", 1)[1]


def multiphysics_workflow_sop(
    physics_domain: str = "general", problem_summary: str = ""
) -> str:
    """Generate the standard 6-stage multiphysics COMSOL 6.0 modeling SOP prompt."""
    return _core.build_sop_workflow_prompt(physics_domain, problem_summary, profile=_PROFILE)


__all__ = [
    "SOP_MULTIPHYSICS_WORKFLOW",
    "get_api_manifest_resource",
    "get_catalog_resource",
    "get_environment_resource",
    "get_full_catalog_resource",
    "get_interface_resource",
    "get_model_resource",
    "multiphysics_workflow_sop",
]
