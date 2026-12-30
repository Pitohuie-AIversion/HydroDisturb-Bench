"""Declarative MCP server factory and optional-extension discovery registry.

Extension Module Hook Contract (for M2–M5 modules):
----------------------------------------------------
Optional extension modules listed in ``OPTIONAL_EXTENSION_MODULES``:
  - ``comsol_mcp_core.hpc_bundle`` (M2: ``prepare_hpc_bundle``)
  - ``comsol_mcp_core.binary_export`` (M3: ``export_field_binary``)
  - ``comsol_mcp_core.cfd_guardrails`` (M4: ``audit_cfd_guardrails``, ``evaluate_tier1_gate``, ``detect_limit_cycle_onset``)
  - ``comsol_mcp_core.watchdog`` (M5: ``watch_solver_log``)
  - ``comsol_mcp_core.ui_panel`` (M5: ``get_dashboard_snapshot`` + ``ui://comsol-mcp/dashboard`` resource)

Each optional module may implement either or both of:
1. ``register_tools(mcp, server_module, profile, bridge_factory) -> dict[str, Callable[..., Any]]``
   Registers its MCP tools on ``mcp`` and returns ``{tool_name: callable}``.
2. ``register_resources(mcp, server_module, profile, bridge_factory) -> dict[str, Callable[..., Any]]``
   Registers its MCP resources on ``mcp`` and returns ``{uri: callable}``.
3. (Or combined) ``register_extension(mcp, server_module, profile, bridge_factory) -> dict[str, dict[str, Callable[..., Any]]]``
   Returning ``{"tools": {...}, "resources": {...}}``.

``register_core_extensions`` safely ignores ``ImportError`` when a milestone module
is not yet implemented, and automatically re-exports every registered tool callable on
``server_module`` (``setattr(server_module, name, fn)``) for ``getattr(server, name)``
contract compatibility.
"""

from __future__ import annotations

import importlib
import inspect
import logging
from collections.abc import Callable
from types import ModuleType
from typing import Any

from .compatibility import ComsolVersionProfile
from .safety import configure_stderr_logging

_INSTALL_HINT = (
    "The optional 'mcp' dependency is required to run the COMSOL MCP server. "
    "Install it with: pip install -e \".[mcp]\""
)

OPTIONAL_EXTENSION_MODULES: tuple[str, ...] = (
    "comsol_mcp_core.hpc_bundle",
    "comsol_mcp_core.binary_export",
    "comsol_mcp_core.cfd_guardrails",
    "comsol_mcp_core.watchdog",
    "comsol_mcp_core.ui_panel",
)


def load_mcp_server_class() -> tuple[type[Any], Any]:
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


def create_mcp_instance(
    server_name: str,
    *,
    server_version: str,
    instructions: str,
    log_level: str = "INFO",
    logger_name: str = "comsol_mcp_core",
    configure_logging_fn: Callable[[str | None], Any] | None = None,
) -> tuple[Any, Any]:
    """Instantiate ``MCPServer`` / ``FastMCP`` with strict stderr-only logging."""
    server_cls, resource_security_cls = load_mcp_server_class()
    if configure_logging_fn is not None:
        configure_logging_fn(log_level)
    else:
        configure_stderr_logging(log_level, logger_name=logger_name)

    options = (
        {"version": server_version}
        if "version" in inspect.signature(server_cls).parameters
        else {}
    )
    log_level_str = (
        logging.getLevelName(log_level)
        if isinstance(log_level, int) and not isinstance(log_level, bool)
        else str(log_level).upper()
    )
    server = server_cls(
        server_name,
        instructions=instructions,
        log_level=log_level_str,
        **options,
    )
    if configure_logging_fn is not None:
        configure_logging_fn(log_level)
    else:
        configure_stderr_logging(log_level, logger_name=logger_name)
    return server, resource_security_cls


def register_core_extensions(
    mcp: Any,
    server_module: ModuleType | Any,
    profile: ComsolVersionProfile,
    bridge_factory: Callable[[], Any],
    *,
    modules: tuple[str, ...] = OPTIONAL_EXTENSION_MODULES,
) -> dict[str, dict[str, Callable[..., Any]]]:
    """Discover and register optional M2–M5 extension modules onto *mcp* and *server_module*."""
    registered_tools: dict[str, Callable[..., Any]] = {}
    registered_resources: dict[str, Callable[..., Any]] = {}

    for mod_name in modules:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue

        ext_fn = getattr(mod, "register_extension", None)
        if callable(ext_fn):
            out = ext_fn(mcp, server_module, profile, bridge_factory)
            if isinstance(out, dict):
                tools_map = out.get("tools") or {}
                res_map = out.get("resources") or {}
                for name, fn in tools_map.items():
                    registered_tools[name] = fn
                    setattr(server_module, name, fn)
                for uri, fn in res_map.items():
                    registered_resources[uri] = fn
            continue

        tools_fn = getattr(mod, "register_tools", None)
        if callable(tools_fn):
            tools_map = tools_fn(mcp, server_module, profile, bridge_factory)
            if isinstance(tools_map, dict):
                for name, fn in tools_map.items():
                    registered_tools[name] = fn
                    setattr(server_module, name, fn)

        res_fn = getattr(mod, "register_resources", None)
        if callable(res_fn):
            res_map = res_fn(mcp, server_module, profile, bridge_factory)
            if isinstance(res_map, dict):
                for uri, fn in res_map.items():
                    registered_resources[uri] = fn

    return {"tools": registered_tools, "resources": registered_resources}


__all__ = [
    "OPTIONAL_EXTENSION_MODULES",
    "create_mcp_instance",
    "load_mcp_server_class",
    "register_core_extensions",
]
