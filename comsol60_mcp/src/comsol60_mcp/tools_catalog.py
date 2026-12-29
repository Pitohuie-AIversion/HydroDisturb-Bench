"""MCP tool handlers for COMSOL 6.0 environment and dynamic physics/coupling catalog discovery."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any, Literal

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
from .errors import InvalidParameterError
from .identity import server_identity
from .jobs import resume_job, submit_solve
from .manifest import get_unsupported_60_summary
from .safety import measure_json_bytes, run_guarded
from .toolbox import (
    get_api_manifest as _toolbox_get_api_manifest,
)
from .toolbox import (
    inspect_interface as _toolbox_inspect_interface,
)

_DEFAULT_DISCOVER_CATALOG = discover_comsol_catalog
_SAFE_PAGE_BYTES = 44_000


def _license_metadata(checked: bool) -> dict[str, Any]:
    if checked:
        return {"licenses_checked": True}
    return {
        "licenses_checked": False,
        "license_warning": (
            "License availability is unknown. False license flags and zero license counts are placeholders. "
            "Use runtime discovery with license checks enabled to verify availability."
        ),
    }


def _license_response(data: dict[str, Any], checked: bool) -> dict[str, Any]:
    """Clear optimistic license defaults only in serialized MCP results."""
    data.update(_license_metadata(checked))
    if checked:
        return data
    if "licensed_products" in data:
        data["licensed_products"] = []
    for key in ("licensed_product_count", "unlicensed_product_count"):
        if key in data:
            data[key] = 0
    counts = data.get("counts", {})
    for key in ("licensed_products", "unlicensed_products", "licensed_physics", "licensed_couplings"):
        if key in counts:
            counts[key] = 0
    items = [data]
    for key in ("physics_interfaces", "multiphysics_couplings", "matches"):
        items.extend(data.get(key, []))
    for item in items:
        for row in (item, item.get("preconditions")):
            if row and "licensed" in row:
                row["licensed"] = False
                if "licensed_sdims" in row:
                    row["licensed_sdims"] = []
    return data


def _fit_page_count(
    max_k: int,
    build_fn: Callable[[int], dict[str, Any]],
    *,
    budget_bytes: int = _SAFE_PAGE_BYTES,
) -> tuple[int, dict[str, Any]]:
    """Adaptively shrink page count (down to 1) until serialized JSON <= budget_bytes."""
    if max_k <= 0:
        return 0, build_fn(0)
    resp = build_fn(max_k)
    if max_k == 1 or measure_json_bytes(resp) <= budget_bytes:
        return max_k, resp
    lo, hi = 1, max_k - 1
    best = 1
    best_resp: dict[str, Any] | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = build_fn(mid)
        if measure_json_bytes(cand) <= budget_bytes:
            best = mid
            best_resp = cand
            lo = mid + 1
        else:
            hi = mid - 1
    if best_resp is None:
        best_resp = build_fn(1)
    return best, best_resp


def _minimal_catalog_item(item: Any) -> dict[str, Any]:
    """Return strictly 8 fields for context-safe minimal pagination (< 45 KB per 200 items)."""
    return {
        "id": item.id,
        "default_tag": item.default_tag,
        "plugin": item.plugin,
        "sdims": list(item.sdims),
        "licensed": bool(item.licensed),
        "is_hidden": bool(item.is_hidden),
        "is_deprecated": bool(item.is_deprecated),
        "is_replaced": bool(item.is_replaced),
    }


def _compact_physics_item(item: Any, *, include_features: bool = False) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": item.id,
        "descr": item.descr,
        "default_tag": item.default_tag,
        "plugin": item.plugin,
        "area": item.area,
        "sdims": list(item.sdims),
        "licensed_sdims": list(item.licensed_sdims),
        "licensed": bool(item.licensed),
        "is_pde": bool(item.is_pde),
    }
    if include_features and item.features:
        entry["features"] = [
            {
                "id": f.get("id", ""),
                "descr": f.get("descr", ""),
                "shortname": f.get("shortname", ""),
                "domainlevels": f.get("domainlevels", []),
                "domaintypes": f.get("domaintypes", []),
            }
            for f in item.features[:20]
            if isinstance(f, dict)
        ]
        if len(item.features) > 20:
            entry["total_features"] = len(item.features)
    return entry


def _compact_coupling_item(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "descr": item.descr,
        "default_tag": item.default_tag,
        "plugin": item.plugin,
        "area": item.area,
        "sdims": list(item.sdims),
        "licensed_sdims": list(item.licensed_sdims),
        "licensed": bool(item.licensed),
        "required_physics": list(item.required_physics),
        "optional_physics": list(item.optional_physics),
    }


def _normalize_fields_mode(fields: str) -> str:
    norm = str(fields or "compact").strip().lower()
    if norm not in ("minimal", "compact", "full"):
        raise InvalidParameterError(
            f"Invalid fields mode {fields!r}; expected 'minimal', 'compact', or 'full'"
        )
    return norm


def _format_physics_item(item: Any, fields_mode: str, *, include_features: bool = False) -> dict[str, Any]:
    if fields_mode == "minimal":
        return _minimal_catalog_item(item)
    if fields_mode == "full":
        return item.model_dump(mode="json")
    return _compact_physics_item(item, include_features=include_features)


def _format_coupling_item(item: Any, fields_mode: str) -> dict[str, Any]:
    if fields_mode == "minimal":
        return _minimal_catalog_item(item)
    if fields_mode == "full":
        return item.model_dump(mode="json")
    return _compact_coupling_item(item)


def inspect_environment_impl(
    *,
    use_runtime: bool = True,
    include_hidden: bool = False,
    include_deprecated: bool = False,
) -> dict[str, Any]:
    """Inspect local COMSOL 6.0 installation, toolchain, license status, and catalog summary."""
    root = _bridge.find_comsol60_root()
    toolchain_info = _bridge.get_comsol60_info(root)
    catalog = discover_comsol_catalog(
        root=root,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    areas = sorted(
        {
            str(area.get("descr") or area.get("tag") or "").strip()
            for area in catalog.physics_areas
            if str(area.get("descr") or area.get("tag") or "").strip()
        }
    )
    response = {
        "status": "SUCCESS",
        "operation": "inspect_environment",
        "mcp_server": server_identity(),
        "solve_parameters": {
            fn.__name__: list(inspect.signature(fn).parameters) for fn in (submit_solve, resume_job)
        },
        "comsol_root": str(root),
        "comsol_version": catalog.comsol_version or toolchain_info.get("readme_version", ""),
        "toolchain": toolchain_info,
        "source": catalog.source,
        "licensed_products": list(catalog.licensed_products),
        "licensed_product_count": len(catalog.licensed_products),
        "unlicensed_product_count": len(catalog.unlicensed_products),
        "plugin_jar_count": len(catalog.plugin_jars),
        "plugin_jars": list(catalog.plugin_jars),
        "physics_areas_sample": areas[:40],
        "counts": dict(catalog.counts),
        "workflow_stages": [
            "geometry",
            "materials",
            "physics",
            "mesh",
            "study",
            "postprocess",
        ],
        "safety_contracts": {
            "copy_on_write": True,
            "sha256_verification": True,
            "atomic_staging": True,
            "solver_lock": True,
            "offscreen_graphics_isolation": True,
            "java_compliance": "11",
            "primary_compiler": "javac",
        },
        "unsupported_64_apis": get_unsupported_60_summary(),
    }
    return _license_response(response, catalog.source != "xml_offline")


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


def _discover_catalog_impl(
    *,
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
    norm_kind = str(kind or "all").strip().lower()
    if norm_kind not in ("all", "physics", "couplings"):
        raise InvalidParameterError(
            f"Invalid kind {kind!r}; expected 'all', 'physics', or 'couplings'"
        )
    norm_fields = _normalize_fields_mode(fields)
    bounded_offset = max(0, int(offset))
    max_cap = 200 if norm_fields == "minimal" else 250
    bounded_limit = max(1, min(int(limit), max_cap))
    per_kind_limit = (
        min(bounded_limit, 90) if (norm_fields == "minimal" and norm_kind == "all") else bounded_limit
    )

    catalog = discover_comsol_catalog(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=check_licenses and use_runtime,
        use_runtime=use_runtime,
    )
    checked = check_licenses and catalog.source != "xml_offline"
    effective_licensed_only = bool(licensed_only and use_runtime and checked)

    if module or sdim is not None or effective_licensed_only:
        phys_matches = _toolbox_search_physics(
            catalog,
            module=module,
            sdim=sdim,
            licensed_only=effective_licensed_only,
        )
        mp_matches = _toolbox_search_couplings(
            catalog,
            module=module,
            sdim=sdim,
            licensed_only=effective_licensed_only,
        )
    else:
        phys_matches = list(catalog.physics_interfaces)
        mp_matches = list(catalog.multiphysics_couplings)

    total_physics = len(phys_matches)
    total_couplings = len(mp_matches)
    avail_p = max(0, total_physics - bounded_offset)
    avail_c = max(0, total_couplings - bounded_offset)

    if norm_kind == "physics":
        max_k = min(per_kind_limit, avail_p)
    elif norm_kind == "couplings":
        max_k = min(per_kind_limit, avail_c)
    else:
        max_k = min(per_kind_limit, max(avail_p, avail_c))

    phys_cache: dict[int, dict[str, Any]] = {}
    mp_cache: dict[int, dict[str, Any]] = {}

    def _get_phys(idx: int) -> dict[str, Any]:
        if idx not in phys_cache:
            phys_cache[idx] = _format_physics_item(phys_matches[idx], norm_fields)
        return phys_cache[idx]

    def _get_mp(idx: int) -> dict[str, Any]:
        if idx not in mp_cache:
            mp_cache[idx] = _format_coupling_item(mp_matches[idx], norm_fields)
        return mp_cache[idx]

    def _build_discover_resp(k: int) -> dict[str, Any]:
        if norm_kind == "physics":
            phys_slice = [
                _get_phys(i) for i in range(bounded_offset, min(total_physics, bounded_offset + k))
            ]
            mp_slice: list[dict[str, Any]] = []
            next_off = bounded_offset + len(phys_slice)
            has_more = next_off < total_physics
        elif norm_kind == "couplings":
            phys_slice = []
            mp_slice = [
                _get_mp(i) for i in range(bounded_offset, min(total_couplings, bounded_offset + k))
            ]
            next_off = bounded_offset + len(mp_slice)
            has_more = next_off < total_couplings
        else:
            phys_slice = [
                _get_phys(i) for i in range(bounded_offset, min(total_physics, bounded_offset + k))
            ]
            mp_slice = [
                _get_mp(i) for i in range(bounded_offset, min(total_couplings, bounded_offset + k))
            ]
            next_off = bounded_offset + k
            has_more = next_off < max(total_physics, total_couplings)

        next_offset = next_off if has_more else None
        resp: dict[str, Any] = {
            "status": "SUCCESS",
            "operation": "discover_catalog",
            "comsol_version": catalog.comsol_version,
            "source": catalog.source,
            "kind": norm_kind,
            "fields": norm_fields,
            "offset": bounded_offset,
            "limit": k if k > 0 else per_kind_limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "total_physics": total_physics,
            "total_couplings": total_couplings,
            "licensed_products": list(catalog.licensed_products),
            "counts": {
                **catalog.counts,
                "matched_physics": total_physics,
                "returned_physics": len(phys_slice),
                "matched_couplings": total_couplings,
                "returned_couplings": len(mp_slice),
            },
            "physics_interfaces": phys_slice,
            "multiphysics_couplings": mp_slice,
        }
        if has_more:
            resp["truncated"] = True
            resp["hint"] = (
                "Catalog output was paginated for context-window efficiency; "
                "pass offset=next_offset or use search_physics / search_couplings."
            )
        return _license_response(resp, checked)

    _, final_resp = _fit_page_count(max_k, _build_discover_resp)
    return final_resp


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
        _discover_catalog_impl,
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
    )


def _search_physics_impl(
    *,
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
    norm_fields = _normalize_fields_mode(fields)
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))
    catalog = discover_comsol_catalog(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    checked = catalog.source != "xml_offline"
    effective_licensed_only = bool(licensed_only and use_runtime and checked)
    matches = _toolbox_search_physics(
        catalog,
        query=query,
        module=module,
        sdim=sdim,
        licensed_only=effective_licensed_only,
    )
    avail = max(0, len(matches) - bounded_offset)
    max_k = min(bounded_limit, avail)
    item_cache: dict[int, dict[str, Any]] = {}

    def _get_item(idx: int) -> dict[str, Any]:
        if idx not in item_cache:
            item_cache[idx] = _format_physics_item(matches[idx], norm_fields, include_features=True)
        return item_cache[idx]

    def _build_search_resp(k: int) -> dict[str, Any]:
        items = [_get_item(i) for i in range(bounded_offset, bounded_offset + k)]
        next_off = bounded_offset + len(items)
        has_more = next_off < len(matches)
        response = {
            "status": "SUCCESS",
            "operation": "search_physics",
            "source": catalog.source,
            "query": query,
            "module": module,
            "sdim": sdim,
            "fields": norm_fields,
            "offset": bounded_offset,
            "limit": k if k > 0 else bounded_limit,
            "total_matches": len(matches),
            "returned_count": len(items),
            "has_more": has_more,
            "next_offset": next_off if has_more else None,
            "truncated": has_more,
            "matches": items,
        }
        return _license_response(response, checked)

    _, final_resp = _fit_page_count(max_k, _build_search_resp)
    return final_resp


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
        _search_physics_impl,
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
    )


def _search_couplings_impl(
    *,
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    required_physics: str = "",
    licensed_only: bool = True,
    use_runtime: bool = True,
    include_hidden: bool = False,
    include_deprecated: bool = False,
    limit: int = 40,
    offset: int = 0,
    fields: str = "compact",
) -> dict[str, Any]:
    norm_fields = _normalize_fields_mode(fields)
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))
    catalog = discover_comsol_catalog(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    checked = catalog.source != "xml_offline"
    effective_licensed_only = bool(licensed_only and use_runtime and checked)
    matches = _toolbox_search_couplings(
        catalog,
        query=query,
        module=module,
        sdim=sdim,
        required_physics=required_physics,
        licensed_only=effective_licensed_only,
    )
    avail = max(0, len(matches) - bounded_offset)
    max_k = min(bounded_limit, avail)
    item_cache: dict[int, dict[str, Any]] = {}

    def _get_item(idx: int) -> dict[str, Any]:
        if idx not in item_cache:
            item_cache[idx] = _format_coupling_item(matches[idx], norm_fields)
        return item_cache[idx]

    def _build_search_resp(k: int) -> dict[str, Any]:
        items = [_get_item(i) for i in range(bounded_offset, bounded_offset + k)]
        next_off = bounded_offset + len(items)
        has_more = next_off < len(matches)
        response = {
            "status": "SUCCESS",
            "operation": "search_couplings",
            "source": catalog.source,
            "query": query,
            "module": module,
            "sdim": sdim,
            "required_physics": required_physics,
            "fields": norm_fields,
            "offset": bounded_offset,
            "limit": k if k > 0 else bounded_limit,
            "total_matches": len(matches),
            "returned_count": len(items),
            "has_more": has_more,
            "next_offset": next_off if has_more else None,
            "truncated": has_more,
            "matches": items,
        }
        return _license_response(response, checked)

    _, final_resp = _fit_page_count(max_k, _build_search_resp)
    return final_resp


def search_couplings(
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    required_physics: str = "",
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
        _search_couplings_impl,
        query=query,
        module=module,
        sdim=sdim,
        required_physics=required_physics,
        licensed_only=licensed_only,
        use_runtime=use_runtime,
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        limit=limit,
        offset=offset,
        fields=fields,
    )


def _get_api_manifest_impl(
    *,
    subsystem: str = "",
    include_catalog_ids: bool = False,
    use_runtime: bool = True,
    offset: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))

    catalog = discover_comsol_catalog(
        include_hidden=True,
        include_deprecated=True,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    manifest = _toolbox_get_api_manifest(
        subsystem=subsystem,
        include_catalog_ids=include_catalog_ids,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
        catalog=catalog,
    )
    data = manifest.model_dump(mode="json")

    if include_catalog_ids:
        all_phys_ids = list(data.get("physics_ids", []))
        all_mp_ids = list(data.get("coupling_ids", []))
        phys_page = all_phys_ids[bounded_offset : bounded_offset + bounded_limit]
        mp_page = all_mp_ids[bounded_offset : bounded_offset + bounded_limit]
        has_more = (bounded_offset + len(phys_page)) < len(all_phys_ids) or (
            bounded_offset + len(mp_page)
        ) < len(all_mp_ids)
        data["physics_ids"] = phys_page
        data["coupling_ids"] = mp_page
    else:
        has_more = False

    data["status"] = "SUCCESS"
    data["operation"] = "get_api_manifest"
    data["subsystem"] = subsystem
    data["offset"] = bounded_offset
    data["limit"] = bounded_limit
    data["has_more"] = has_more
    data["next_offset"] = (bounded_offset + bounded_limit) if has_more else None
    data.update(_license_metadata(catalog.source != "xml_offline"))
    return data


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
        _get_api_manifest_impl,
        subsystem=subsystem,
        include_catalog_ids=include_catalog_ids,
        use_runtime=use_runtime,
        offset=offset,
        limit=limit,
    )


def _inspect_interface_impl(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    use_runtime: bool = True,
) -> dict[str, Any]:
    catalog = None
    if discover_comsol_catalog is not _DEFAULT_DISCOVER_CATALOG:
        catalog = discover_comsol_catalog(
            include_hidden=True,
            include_deprecated=True,
            check_licenses=check_licenses and use_runtime,
            use_runtime=use_runtime,
        )
    response = _toolbox_inspect_interface(
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        catalog=catalog,
    )
    checked = check_licenses and (catalog.source != "xml_offline" if catalog else use_runtime)
    return _license_response(response, checked)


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
        _inspect_interface_impl,
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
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
