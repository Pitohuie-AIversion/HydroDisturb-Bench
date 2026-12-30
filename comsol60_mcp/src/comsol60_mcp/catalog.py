"""COMSOL 6.0 catalog adapter delegating to comsol_mcp_core.catalog."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.catalog as _core
from comsol_mcp_core.catalog import (
    check_interface_preconditions,
    get_full_catalog,
    raise_for_preconditions,
)
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.schemas import ComsolCatalog

from . import java_bridge as _bridge


def parse_plugin_xml_catalog(root: Path | None = None) -> dict[str, Any]:
    return _core.parse_plugin_xml_catalog(root, profile=_PROFILE)


def discover_comsol_catalog(
    *,
    root: Path | None = None,
    include_hidden: bool = False,
    include_deprecated: bool = False,
    check_licenses: bool = True,
    use_runtime: bool = True,
    process_runner: Any = None,
    timeout_sec: float | None = 120.0,
) -> ComsolCatalog:
    return _core.discover_comsol_catalog(
        root=root,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        process_runner=process_runner,
        timeout_sec=timeout_sec,
        profile=_PROFILE,
        bridge_mod=_bridge,
    )


def search_physics(
    catalog: ComsolCatalog,
    *,
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    licensed_only: bool = True,
) -> list[Any]:
    return _core.search_physics(
        catalog, query=query, module=module, sdim=sdim, licensed_only=licensed_only
    )


def search_couplings(
    catalog: ComsolCatalog,
    *,
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    required_physics: str = "",
    physics_id: str = "",
    licensed_only: bool = True,
) -> list[Any]:
    return _core.search_couplings(
        catalog,
        query=query,
        module=module,
        sdim=sdim,
        required_physics=required_physics,
        physics_id=physics_id,
        licensed_only=licensed_only,
    )


__all__ = [
    "ComsolCatalog",
    "check_interface_preconditions",
    "discover_comsol_catalog",
    "get_full_catalog",
    "parse_plugin_xml_catalog",
    "raise_for_preconditions",
    "search_couplings",
    "search_physics",
]
