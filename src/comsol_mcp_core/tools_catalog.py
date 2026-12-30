"""Shared MCP tool handler implementations for COMSOL environment and catalog discovery."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from .catalog import (
    discover_comsol_catalog as _default_discover_catalog,
)
from .catalog import (
    search_couplings as _default_search_couplings,
)
from .catalog import (
    search_physics as _default_search_physics,
)
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import InvalidParameterError
from .manifest import get_unsupported_summary
from .safety import measure_json_bytes
from .toolbox import (
    get_api_manifest as _default_get_api_manifest,
)
from .toolbox import (
    inspect_interface as _default_inspect_interface,
)

_SAFE_PAGE_BYTES = 45 * 1024


def _license_metadata(
    checked: bool, profile: ComsolVersionProfile = PROFILE_64
) -> dict[str, Any]:
    meta: dict[str, Any]
    if checked:
        meta = {"license_checked": True}
    else:
        meta = {
            "license_checked": False,
            "license_warning": (
                "License availability is unknown. False license flags and zero license counts are placeholders. "
                "Use runtime discovery with license checks enabled to verify availability."
            ),
        }
    if profile.version != "6.4":
        meta["licenses_checked"] = checked
    return meta


def _license_response(
    data: dict[str, Any],
    checked: bool,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    """Clear optimistic license defaults only in serialized MCP results."""
    data.update(_license_metadata(checked, profile=profile))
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
        "module": item.module,
        "licensed": bool(item.licensed),
        "sdims": list(item.sdims),
        "licensed_sdims": list(item.licensed_sdims),
        "is_hidden": bool(item.is_hidden),
        "is_deprecated": bool(item.is_deprecated),
        "is_replaced": bool(item.is_replaced),
        "requires_products": list(item.requires_products),
    }
    if include_features:
        entry["features"] = list(item.features[:12])
        entry["feature_count"] = len(item.features)
    return entry


def _compact_coupling_item(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "descr": item.descr,
        "default_tag": item.default_tag,
        "module": item.module,
        "licensed": bool(item.licensed),
        "sdims": list(item.sdims),
        "licensed_sdims": list(item.licensed_sdims),
        "is_hidden": bool(item.is_hidden),
        "is_deprecated": bool(item.is_deprecated),
        "is_replaced": bool(item.is_replaced),
        "requires_products": list(item.requires_products),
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
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
    find_root_fn: Callable[[], Any] | None = None,
    get_info_fn: Callable[[Any], dict[str, Any]] | None = None,
    discover_fn: Callable[..., Any] | None = None,
    server_identity_fn: Callable[[], dict[str, Any]] | None = None,
    gpu_inspect_fn: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Inspect COMSOL installation, toolchain, license status, and catalog summary."""
    root = find_root_fn() if find_root_fn is not None else bridge_mod.find_comsol_root()
    toolchain_info = (
        get_info_fn(root)
        if get_info_fn is not None
        else (bridge_mod.get_comsol_info(root) if bridge_mod is not None else {})
    )
    disc = _default_discover_catalog if discover_fn is None else discover_fn
    catalog = disc(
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
    resp: dict[str, Any] = {
        "status": "SUCCESS",
        "operation": "inspect_environment",
        "comsol_root": str(root),
        "comsol_version": catalog.comsol_version
        or (toolchain_info.get("readme_version", "") if isinstance(toolchain_info, dict) else ""),
        "source": catalog.source,
        "licensed_product_count": len(catalog.licensed_products),
        "licensed_products": list(catalog.licensed_products),
        "unlicensed_product_count": len(catalog.unlicensed_products),
        "counts": dict(catalog.counts),
        "physics_areas_count": len(areas),
        "physics_areas_sample": areas[:30],
        "license_checked": bool(use_runtime and catalog.source != "xml_offline"),
        "safety_contracts": {
            "cow_no_overwrite": True,
            "atomic_staging_publish": True,
            "cross_process_solver_lock": True,
            "stdout_pure_json_rpc": True,
            "offscreen_graphics_isolation": True,
        },
    }
    if profile.version != "6.4":
        resp["licenses_checked"] = resp["license_checked"]
        resp["toolchain"] = toolchain_info
        resp["safety_contracts"]["java_compliance"] = (
            "-1.7" if profile.java_source_level == "1.7" else profile.java_source_level
        )
        if profile.javac_present:
            resp["safety_contracts"]["primary_compiler"] = "javac"
        resp["unsupported_64_apis"] = get_unsupported_summary(profile)
    else:
        if gpu_inspect_fn is not None:
            resp["gpu_capability"] = gpu_inspect_fn()
    if server_identity_fn is not None:
        resp["mcp_server"] = server_identity_fn()
    return _license_response(
        resp, bool(use_runtime and catalog.source != "xml_offline"), profile=profile
    )


def discover_catalog_impl(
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
    discover_fn: Callable[..., Any] | None = None,
    search_physics_fn: Callable[..., list[Any]] | None = None,
    search_couplings_fn: Callable[..., list[Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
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

    disc = _default_discover_catalog if discover_fn is None else discover_fn
    s_phys = _default_search_physics if search_physics_fn is None else search_physics_fn
    s_mp = _default_search_couplings if search_couplings_fn is None else search_couplings_fn

    catalog = disc(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=check_licenses and use_runtime,
        use_runtime=use_runtime,
    )
    checked = check_licenses and catalog.source != "xml_offline"
    effective_licensed_only = bool(licensed_only and use_runtime and checked)

    if module or sdim is not None or effective_licensed_only:
        phys_matches = s_phys(
            catalog,
            module=module,
            sdim=sdim,
            licensed_only=effective_licensed_only,
        )
        mp_matches = s_mp(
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
        return _license_response(resp, checked, profile=profile)

    _, final_resp = _fit_page_count(max_k, _build_discover_resp)
    return final_resp


def search_physics_impl(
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
    discover_fn: Callable[..., Any] | None = None,
    search_physics_fn: Callable[..., list[Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    norm_fields = _normalize_fields_mode(fields)
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))
    disc = _default_discover_catalog if discover_fn is None else discover_fn
    s_phys = _default_search_physics if search_physics_fn is None else search_physics_fn

    catalog = disc(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    checked = catalog.source != "xml_offline"
    matches = s_phys(
        catalog,
        query=query,
        module=module,
        sdim=sdim,
        licensed_only=bool(licensed_only and use_runtime and checked),
    )
    total = len(matches)
    max_k = min(bounded_limit, max(0, total - bounded_offset))
    cache: dict[int, dict[str, Any]] = {}

    def _get(idx: int) -> dict[str, Any]:
        if idx not in cache:
            cache[idx] = _format_physics_item(matches[idx], norm_fields, include_features=True)
        return cache[idx]

    def _build_resp(k: int) -> dict[str, Any]:
        sliced = [_get(i) for i in range(bounded_offset, min(total, bounded_offset + k))]
        next_off = bounded_offset + len(sliced)
        has_more = next_off < total
        return _license_response(
            {
                "status": "SUCCESS",
                "operation": "search_physics",
                "query": query,
                "module": module,
                "sdim": sdim,
                "fields": norm_fields,
                "offset": bounded_offset,
                "limit": k if k > 0 else bounded_limit,
                "total_matches": total,
                "returned": len(sliced),
                "has_more": has_more,
                "next_offset": next_off if has_more else None,
                "source": catalog.source,
                "matches": sliced,
            },
            checked,
            profile=profile,
        )

    _, final_resp = _fit_page_count(max_k, _build_resp)
    return final_resp


def search_couplings_impl(
    *,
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
    discover_fn: Callable[..., Any] | None = None,
    search_couplings_fn: Callable[..., list[Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    norm_fields = _normalize_fields_mode(fields)
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))
    disc = _default_discover_catalog if discover_fn is None else discover_fn
    s_mp = _default_search_couplings if search_couplings_fn is None else search_couplings_fn

    catalog = disc(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    checked = catalog.source != "xml_offline"
    matches = s_mp(
        catalog,
        query=query,
        module=module,
        sdim=sdim,
        physics_id=physics_id,
        licensed_only=bool(licensed_only and use_runtime and checked),
    )
    total = len(matches)
    max_k = min(bounded_limit, max(0, total - bounded_offset))
    cache: dict[int, dict[str, Any]] = {}

    def _get(idx: int) -> dict[str, Any]:
        if idx not in cache:
            cache[idx] = _format_coupling_item(matches[idx], norm_fields)
        return cache[idx]

    def _build_resp(k: int) -> dict[str, Any]:
        sliced = [_get(i) for i in range(bounded_offset, min(total, bounded_offset + k))]
        next_off = bounded_offset + len(sliced)
        has_more = next_off < total
        return _license_response(
            {
                "status": "SUCCESS",
                "operation": "search_couplings",
                "query": query,
                "module": module,
                "sdim": sdim,
                "physics_id": physics_id,
                "fields": norm_fields,
                "offset": bounded_offset,
                "limit": k if k > 0 else bounded_limit,
                "total_matches": total,
                "returned": len(sliced),
                "has_more": has_more,
                "next_offset": next_off if has_more else None,
                "source": catalog.source,
                "matches": sliced,
            },
            checked,
            profile=profile,
        )

    _, final_resp = _fit_page_count(max_k, _build_resp)
    return final_resp


def get_api_manifest_impl(
    *,
    subsystem: str = "",
    include_catalog_ids: bool = False,
    use_runtime: bool = True,
    offset: int = 0,
    limit: int = 200,
    discover_fn: Callable[..., Any] | None = None,
    get_manifest_fn: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))

    disc = _default_discover_catalog if discover_fn is None else discover_fn
    manifest_fn = _default_get_api_manifest if get_manifest_fn is None else get_manifest_fn

    catalog = disc(
        include_hidden=True,
        include_deprecated=True,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
    )
    manifest = manifest_fn(
        subsystem=subsystem,
        include_catalog_ids=include_catalog_ids,
        check_licenses=use_runtime,
        use_runtime=use_runtime,
        catalog=catalog,
        profile=profile,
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
    data.update(_license_metadata(catalog.source != "xml_offline", profile=profile))
    return data


def inspect_interface_impl(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    use_runtime: bool = True,
    discover_fn: Callable[..., Any] | None = None,
    inspect_fn: Callable[..., dict[str, Any]] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    default_discover_sentinel: Any = None,
) -> dict[str, Any]:
    disc = _default_discover_catalog if discover_fn is None else discover_fn
    sentinel = _default_discover_catalog if default_discover_sentinel is None else default_discover_sentinel
    catalog = None
    if disc is not sentinel:
        catalog = disc(
            include_hidden=True,
            include_deprecated=True,
            check_licenses=check_licenses and use_runtime,
            use_runtime=use_runtime,
        )
    fn = _default_inspect_interface if inspect_fn is None else inspect_fn
    response = fn(
        interface_id,
        kind=kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        catalog=catalog,
        profile=profile,
    )
    checked = check_licenses and (catalog.source != "xml_offline" if catalog else use_runtime)
    return _license_response(response, checked, profile=profile)


__all__ = [
    "discover_catalog_impl",
    "get_api_manifest_impl",
    "inspect_environment_impl",
    "inspect_interface_impl",
    "search_couplings_impl",
    "search_physics_impl",
]
