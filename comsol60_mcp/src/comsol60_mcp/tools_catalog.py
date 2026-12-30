"""MCP tool handlers for COMSOL 6.0 environment and dynamic physics/coupling catalog discovery."""

from __future__ import annotations

from typing import Any, Literal

import comsol_mcp_core.tools_catalog as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE

from . import java_bridge as _bridge
from .catalog import (
    discover_comsol_catalog,
)
from .catalog import (
    search_couplings as _toolbox_search_couplings,
)
from .catalog import (
    search_physics as _toolbox_search_physics,
)
from .identity import server_identity
from .jobs import resume_job, submit_solve  # noqa: F401
from .safety import run_guarded
from .toolbox import (
    get_api_manifest as _toolbox_get_api_manifest,
)
from .toolbox import (
    inspect_interface as _toolbox_inspect_interface,
)

_DEFAULT_DISCOVER_CATALOG = discover_comsol_catalog
def _license_metadata(checked: bool) -> dict[str, Any]:
    return _core._license_metadata(checked, profile=_PROFILE)


def inspect_environment_impl(
    *,
    use_runtime: bool = True,
    include_hidden: bool = False,
    include_deprecated: bool = False,
) -> dict[str, Any]:
    return _core.inspect_environment_impl(
        use_runtime=use_runtime,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        profile=_PROFILE,
        bridge_mod=_bridge,
        find_root_fn=_bridge.find_comsol60_root,
        get_info_fn=_bridge.get_comsol60_info,
        discover_fn=discover_comsol_catalog,
        server_identity_fn=server_identity,
    )


def inspect_environment(
    use_runtime: bool = True,
    include_hidden: bool = False,
    include_deprecated: bool = False,
) -> dict[str, Any]:
    """Inspect local COMSOL 6.0 installation, toolchain, licensed modules, and capability summary."""
    return run_guarded(
        "inspect_environment",
        inspect_environment_impl,
        use_runtime=use_runtime,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
    )


def discover_catalog(
    include_hidden: bool = False,
    include_deprecated: bool = False,
    check_licenses: bool = True,
    use_runtime: bool = True,
    module: str = "",
    sdim: int | None = None,
    licensed_only: bool = True,
    limit: int = 80,
    offset: int = 0,
    kind: Literal["all", "physics", "couplings"] = "all",
    fields: str = "compact",
) -> dict[str, Any]:
    """Discover installed COMSOL 6.0 physics interfaces, multiphysics couplings, and license status."""
    return run_guarded(
        "discover_catalog",
        _core.discover_catalog_impl,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        module=module,
        sdim=sdim,
        licensed_only=licensed_only,
        limit=limit,
        offset=offset,
        kind=kind,
        fields=fields,
        discover_fn=discover_comsol_catalog,
        search_physics_fn=_toolbox_search_physics,
        search_couplings_fn=_toolbox_search_couplings,
        profile=_PROFILE,
    )


def search_physics(
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    licensed_only: bool = True,
    use_runtime: bool = True,
    include_hidden: bool = False,
    include_deprecated: bool = False,
    limit: int = 40,
    offset: int = 0,
    fields: str = "compact",
) -> dict[str, Any]:
    """Search discovered COMSOL 6.0 physics interfaces by keyword, module, dimension, and license."""
    return run_guarded(
        "search_physics",
        _core.search_physics_impl,
        query=query,
        module=module,
        sdim=sdim,
        licensed_only=licensed_only,
        use_runtime=use_runtime,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        limit=limit,
        offset=offset,
        fields=fields,
        discover_fn=discover_comsol_catalog,
        search_physics_fn=_toolbox_search_physics,
        profile=_PROFILE,
    )


def search_couplings(
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    physics_id: str = "",
    licensed_only: bool = True,
    use_runtime: bool = True,
    include_hidden: bool = False,
    include_deprecated: bool = False,
    limit: int = 40,
    offset: int = 0,
    fields: str = "compact",
) -> dict[str, Any]:
    """Search discovered COMSOL 6.0 multiphysics couplings by keyword, module, dimension, or physics ID."""
    return run_guarded(
        "search_couplings",
        _core.search_couplings_impl,
        query=query,
        module=module,
        sdim=sdim,
        physics_id=physics_id,
        licensed_only=licensed_only,
        use_runtime=use_runtime,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        limit=limit,
        offset=offset,
        fields=fields,
        discover_fn=discover_comsol_catalog,
        search_couplings_fn=_toolbox_search_couplings,
        profile=_PROFILE,
    )


def get_api_manifest(
    subsystem: str = "",
    include_catalog_ids: bool = False,
    use_runtime: bool = True,
    offset: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    """Retrieve the canonical COMSOL 6.0 Model API subsystem manifest and optional paginated IDs."""
    return run_guarded(
        "get_api_manifest",
        _core.get_api_manifest_impl,
        subsystem=subsystem,
        include_catalog_ids=include_catalog_ids,
        use_runtime=use_runtime,
        offset=offset,
        limit=limit,
        discover_fn=discover_comsol_catalog,
        get_manifest_fn=_toolbox_get_api_manifest,
        profile=_PROFILE,
    )


def inspect_interface(
    interface_id: str,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    use_runtime: bool = True,
) -> dict[str, Any]:
    """Inspect a COMSOL 6.0 physics or multiphysics coupling interface and evaluate its preconditions."""
    return run_guarded(
        "inspect_interface",
        _core.inspect_interface_impl,
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        discover_fn=discover_comsol_catalog,
        inspect_fn=_toolbox_inspect_interface,
        profile=_PROFILE,
        default_discover_sentinel=_DEFAULT_DISCOVER_CATALOG,
    )


__all__ = [
    "discover_catalog",
    "get_api_manifest",
    "inspect_environment",
    "inspect_environment_impl",
    "inspect_interface",
    "search_couplings",
    "search_physics",
]
