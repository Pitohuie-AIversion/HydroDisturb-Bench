"""Offline plugin.xml + live runtime COMSOL physics and multiphysics catalog discovery."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import (
    ApiUnsupportedError,
    ComsolConnectionError,
    InvalidParameterError,
    NodeNotFoundError,
)
from .java_bridge_base import find_comsol_root_for_profile
from .manifest import get_subsystem_manifest, get_unsupported_summary
from .schemas import (
    ComsolCatalog,
    InterfacePreconditionReport,
    ModelApiManifest,
    MultiphysicsCouplingInfo,
    MultiphysicsTemplateInfo,
    PhysicsInterfaceInfo,
    PreconditionIssue,
)

_SDIM_INT_MAP: dict[str, int] = {
    "0": 0,
    "0d": 0,
    "zerod": 0,
    "1": 1,
    "1d": 1,
    "oned": 1,
    "axi1d": 1,
    "1daxi": 1,
    "2": 2,
    "2d": 2,
    "twod": 2,
    "axi2d": 2,
    "2daxi": 2,
    "3": 3,
    "3d": 3,
    "threed": 3,
}


def _sdim_to_int(token: str) -> int | None:
    cleaned = token.strip().lower().replace("-", "").replace("_", "")
    return _SDIM_INT_MAP.get(cleaned)


def _split_csv(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_feature_element(el: ET.Element) -> dict[str, Any]:
    children = [_parse_feature_element(child) for child in el.findall("featureid")]
    return {
        "id": el.attrib.get("id", ""),
        "descr": el.attrib.get("descr", ""),
        "shortname": el.attrib.get("shortname", ""),
        "domainlevels": _split_csv(el.attrib.get("domainlevels", "")),
        "domaintypes": _split_csv(el.attrib.get("domaintypes", "")),
        "singleton": el.attrib.get("singleton", "").lower() == "true",
        "children": children,
    }


def _plugin_short_name(jar_name: str) -> str:
    stem = jar_name[:-4] if jar_name.lower().endswith(".jar") else jar_name
    return stem.split("_", 1)[0]


def _normalize_license_tokens(el: ET.Element) -> tuple[list[str], list[list[str]]]:
    tokens: list[str] = []
    clauses: list[list[str]] = []
    for lic_el in el.findall("license"):
        clause = [tok.upper() for tok in _split_csv(lic_el.attrib.get("licenses", ""))]
        if clause:
            clauses.append(clause)
            tokens.extend(clause)
    return sorted(set(tokens)), clauses


def parse_plugin_xml_catalog(
    comsol_root: Path | None = None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> dict[str, Any]:
    """Scan ``plugins/com.comsol.*.jar!/plugin.xml`` without launching a JVM.

    Extracts ``<physicsid>``, ``<featureid>``, ``<physicsarea>``, ``<license>``,
    and ``<multiphysics>`` metadata directly from installed COMSOL plugin archives.
    License tokens are normalized to uppercase to match ``LicenseType``.
    """
    if comsol_root is not None:
        root = Path(comsol_root)
    elif bridge_mod is not None:
        root = bridge_mod.find_comsol_root()
    else:
        root = find_comsol_root_for_profile(profile)
    plugins_dir = root / "plugins"
    if not plugins_dir.is_dir():
        raise ComsolConnectionError(f"COMSOL plugins directory not found: {plugins_dir}")

    jars = sorted(plugins_dir.glob("com.comsol.*.jar"))
    physics: dict[str, dict[str, Any]] = {}
    multiphysics: dict[str, dict[str, Any]] = {}
    physics_areas: list[dict[str, Any]] = []
    physics_area_map: dict[str, str] = {}
    matched_jars: list[str] = []
    physics_jars: list[str] = []

    for jar in jars:
        try:
            with zipfile.ZipFile(jar) as zf:
                if "plugin.xml" not in zf.namelist():
                    continue
                xml_bytes = zf.read("plugin.xml")
        except (OSError, zipfile.BadZipFile):
            continue

        try:
            tree = ET.fromstring(xml_bytes)
        except ET.ParseError:
            continue

        plugin_name = _plugin_short_name(jar.name)
        jar_matched = False
        jar_has_physics = False

        for area_el in tree.iter("physicsarea"):
            jar_matched = True
            physics_areas.append(
                {
                    "tag": area_el.attrib.get("tag", ""),
                    "descr": area_el.attrib.get("descr", ""),
                    "parent_area": area_el.attrib.get("area", ""),
                    "weight": area_el.attrib.get("weight", ""),
                    "plugin": plugin_name,
                    "jar": jar.name,
                }
            )

        for nav_phys in tree.iter("physics"):
            pid = nav_phys.attrib.get("id", "").strip()
            area = nav_phys.attrib.get("area", "").strip()
            if pid and area:
                physics_area_map.setdefault(pid, area)
                jar_matched = True

        for phys_el in tree.iter("physicsid"):
            pid = phys_el.attrib.get("id", "").strip()
            if not pid:
                continue
            jar_matched = True
            jar_has_physics = True
            licenses, license_clauses = _normalize_license_tokens(phys_el)
            features = [_parse_feature_element(f) for f in phys_el.findall("featureid")]
            reference = phys_el.attrib.get("reference", "")
            descr = phys_el.attrib.get("descr", "")
            sdims = _split_csv(phys_el.attrib.get("sdimtypes", ""))
            is_deprecated = "deprecated" in reference.lower() or (
                profile.version != "6.4" and "deprecated" in descr.lower()
            )
            entry = {
                "id": pid,
                "descr": descr,
                "shortname": phys_el.attrib.get("shortname", ""),
                "plugin": plugin_name,
                "jar": jar.name,
                "sdims": sdims,
                "licenses": licenses,
                "license_clauses": license_clauses,
                "features": features,
                "reference": reference,
                "is_deprecated": is_deprecated,
                "area": physics_area_map.get(pid, ""),
            }
            if pid not in physics:
                physics[pid] = entry
            else:
                existing = physics[pid]
                existing["sdims"] = sorted(set(existing["sdims"]) | set(sdims))
                existing["licenses"] = sorted(set(existing["licenses"]) | set(licenses))
                if license_clauses:
                    existing["license_clauses"] = existing.get("license_clauses", []) + license_clauses
                if not existing["features"] and features:
                    existing["features"] = features

        for mp_el in tree.iter("multiphysics"):
            mp_id = mp_el.attrib.get("id", "").strip()
            if not mp_id:
                continue
            jar_matched = True
            licenses, license_clauses = _normalize_license_tokens(mp_el)
            contained = [
                c.attrib.get("id", "").strip()
                for c in mp_el.findall("containedphysics")
                if c.attrib.get("id", "").strip()
            ]
            couplings = [
                {
                    "id": c.attrib.get("id", "").strip(),
                    "coupled": _split_csv(c.attrib.get("coupled", "")),
                }
                for c in mp_el.findall("coupling")
                if c.attrib.get("id", "").strip()
            ]
            sdims = _split_csv(mp_el.attrib.get("sdimtypes", ""))
            area = mp_el.attrib.get("area", "")
            if mp_id not in multiphysics:
                multiphysics[mp_id] = {
                    "id": mp_id,
                    "descr": mp_el.attrib.get("descr", ""),
                    "plugin": plugin_name,
                    "jar": jar.name,
                    "area": area,
                    "sdims": sdims,
                    "licenses": licenses,
                    "license_clauses": license_clauses,
                    "contained_physics": contained,
                    "couplings": couplings,
                }
            else:
                existing_mp = multiphysics[mp_id]
                existing_mp["sdims"] = sorted(set(existing_mp["sdims"]) | set(sdims))
                existing_mp["licenses"] = sorted(set(existing_mp["licenses"]) | set(licenses))
                if license_clauses:
                    existing_mp["license_clauses"] = (
                        existing_mp.get("license_clauses", []) + license_clauses
                    )

        if jar_matched:
            matched_jars.append(jar.name)
        if jar_has_physics:
            physics_jars.append(jar.name)

    # Backfill area from nav map if <physics> came after <physicsid>
    for pid, entry in physics.items():
        if not entry.get("area") and pid in physics_area_map:
            entry["area"] = physics_area_map[pid]

    return {
        "comsol_root": str(root),
        "plugin_jars": matched_jars,
        "physics_jars": physics_jars,
        "physics": physics,
        "multiphysics": multiphysics,
        "physics_areas": physics_areas,
        "counts": {
            "scanned_jars": len(jars),
            "matched_jars": len(matched_jars),
            "physics_jars": len(physics_jars),
            "physics": len(physics),
            "multiphysics": len(multiphysics),
            "physics_areas": len(physics_areas),
        },
    }


def _try_parse_xml(
    root: Path | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> dict[str, Any] | None:
    try:
        return parse_plugin_xml_catalog(root, profile=profile, bridge_mod=bridge_mod)
    except ComsolConnectionError:
        return None


def _build_template_crosslinks(
    xml_mp: dict[str, dict[str, Any]],
) -> tuple[list[MultiphysicsTemplateInfo], dict[str, list[dict[str, Any]]]]:
    templates: list[MultiphysicsTemplateInfo] = []
    crosslinks: dict[str, list[dict[str, Any]]] = {}
    for entry in xml_mp.values():
        tpl = MultiphysicsTemplateInfo(
            id=entry["id"],
            descr=entry.get("descr", ""),
            plugin=entry.get("plugin", ""),
            jar=entry.get("jar", ""),
            area=entry.get("area", ""),
            sdims=list(entry.get("sdims", [])),
            licenses=list(entry.get("licenses", [])),
            contained_physics=list(entry.get("contained_physics", [])),
            couplings=list(entry.get("couplings", [])),
        )
        templates.append(tpl)
        summary = {
            "template_id": tpl.id,
            "descr": tpl.descr,
            "plugin": tpl.plugin,
            "area": tpl.area,
            "contained_physics": list(tpl.contained_physics),
            "sdims": list(tpl.sdims),
            "licenses": list(tpl.licenses),
        }
        crosslinks.setdefault(tpl.id, []).append(summary)
        for c in tpl.couplings:
            cid = str(c.get("id", "")).strip()
            if cid:
                crosslinks.setdefault(cid, []).append(
                    {**summary, "coupled": list(c.get("coupled", []))}
                )
    return templates, crosslinks


def discover_comsol_catalog(
    root: Path | None = None,
    *,
    include_hidden: bool = False,
    include_deprecated: bool = False,
    check_licenses: bool = True,
    use_runtime: bool = True,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> ComsolCatalog:
    """Discover installed COMSOL physics interfaces and multiphysics couplings.

    When ``use_runtime=True`` (default), queries the live COMSOL Java bridge
    (``ApplModeCreatorManager`` + ``ModelUtil.hasProduct``) and merges the result
    with offline ``plugin.xml`` area, feature, and ``<multiphysics>`` template metadata.
    When ``use_runtime=False``, builds an offline catalog strictly from ``plugin.xml``.
    """
    xml_data = _try_parse_xml(root, profile=profile, bridge_mod=bridge_mod)

    if not use_runtime:
        if xml_data is None:
            xml_data = parse_plugin_xml_catalog(root, profile=profile, bridge_mod=bridge_mod)
        xml_physics: dict[str, dict[str, Any]] = xml_data.get("physics", {})
        xml_mp: dict[str, dict[str, Any]] = xml_data.get("multiphysics", {})
        mp_templates, template_links = _build_template_crosslinks(xml_mp)

        phys_list: list[PhysicsInterfaceInfo] = []
        for entry in xml_physics.values():
            is_dep = bool(entry.get("is_deprecated", False))
            if not include_deprecated and is_dep:
                continue
            sdims = list(entry.get("sdims", []))
            licenses = list(entry.get("licenses", []))
            clauses = list(entry.get("license_clauses", []))
            lic_reqs = {"ALL": clauses} if clauses else ({"ALL": [[lic] for lic in licenses]} if licenses else {})
            # A physicsid declaration does not establish wizard visibility.
            # For example, 6.4 lists VmFormulationTest in XML without flags
            # while the runtime marks it as a hidden development interface.
            vis = "deprecated" if is_dep else "unknown"
            phys_list.append(
                PhysicsInterfaceInfo(
                    id=entry["id"],
                    descr=entry.get("descr", ""),
                    default_tag=entry.get("shortname", ""),
                    plugin=entry.get("plugin", ""),
                    sdims=sdims,
                    sdim_unrestricted=len(sdims) == 0,
                    is_deprecated=is_dep,
                    reference=entry.get("reference", ""),
                    visibility_status=vis,
                    license_requirements=lic_reqs,
                    licensed_sdims=sdims,
                    licensed=True,
                    area=entry.get("area", ""),
                    shortname=entry.get("shortname", ""),
                    licenses=licenses,
                    features=list(entry.get("features", [])),
                )
            )

        mp_list: list[MultiphysicsCouplingInfo] = []
        for entry in xml_mp.values():
            sdims = list(entry.get("sdims", []))
            licenses = list(entry.get("licenses", []))
            clauses = list(entry.get("license_clauses", []))
            lic_reqs = {"ALL": clauses} if clauses else ({"ALL": [[lic] for lic in licenses]} if licenses else {})
            mp_list.append(
                MultiphysicsCouplingInfo(
                    id=entry["id"],
                    descr=entry.get("descr", ""),
                    plugin=entry.get("plugin", ""),
                    sdims=sdims,
                    sdim_unrestricted=len(sdims) == 0,
                    required_physics=list(entry.get("contained_physics", [])),
                    visibility_status="unknown",
                    license_requirements=lic_reqs,
                    licensed_sdims=sdims,
                    licensed=True,
                    area=entry.get("area", ""),
                    licenses=licenses,
                    wizard_templates=list(template_links.get(entry["id"], [])),
                )
            )

        return ComsolCatalog(
            comsol_version="",
            source="xml_offline",
            plugin_jars=list(xml_data.get("physics_jars", [])),
            physics_interfaces=phys_list,
            multiphysics_couplings=mp_list,
            multiphysics_templates=mp_templates,
            physics_areas=list(xml_data.get("physics_areas", [])),
            counts={
                "physics_jars": len(xml_data.get("physics_jars", [])),
                "physics_interfaces": len(phys_list),
                "multiphysics_couplings": len(mp_list),
                "multiphysics_templates": len(mp_templates),
            },
        )

    if bridge_mod is None:
        raise ComsolConnectionError("Runtime catalog discovery requires a COMSOL bridge adapter")
    runtime = bridge_mod.discover_catalog(
        include_hidden=include_hidden,
        include_deprecated=include_deprecated,
        check_licenses=check_licenses,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )

    xml_physics = xml_data.get("physics", {}) if xml_data else {}
    xml_mp = xml_data.get("multiphysics", {}) if xml_data else {}
    mp_templates, template_links = _build_template_crosslinks(xml_mp)

    phys_items: list[PhysicsInterfaceInfo] = []
    for raw in runtime.get("physics_interfaces", []):
        pid = str(raw.get("id", ""))
        xmeta = xml_physics.get(pid, {})
        sdims = list(raw.get("sdims", xmeta.get("sdims", [])))
        is_hidden = bool(raw.get("is_hidden", False))
        is_dep = bool(raw.get("is_deprecated", xmeta.get("is_deprecated", False)))
        is_rep = bool(raw.get("is_replaced", False))
        is_dev = bool(raw.get("is_develop", False))
        vis = str(raw.get("visibility_status") or _compute_visibility(is_hidden, is_dep, is_rep, is_dev))
        phys_items.append(
            PhysicsInterfaceInfo(
                id=pid,
                descr=str(raw.get("descr") or xmeta.get("descr") or ""),
                default_tag=str(raw.get("default_tag") or xmeta.get("shortname") or ""),
                plugin=str(raw.get("plugin") or xmeta.get("plugin") or ""),
                sdims=sdims,
                sdim_unrestricted=bool(raw.get("sdim_unrestricted", len(sdims) == 0)),
                is_pde=bool(raw.get("is_pde", False)),
                is_hidden=is_hidden,
                is_publicly_hidden=bool(raw.get("is_publicly_hidden", False)),
                is_hidden_in_wizard=bool(raw.get("is_hidden_in_wizard", False)),
                is_deprecated=is_dep,
                is_replaced=is_rep,
                is_develop=is_dev,
                is_singleton=bool(raw.get("is_singleton", False)),
                reference=str(raw.get("reference") or xmeta.get("reference") or ""),
                containing_physics_ids=list(raw.get("containing_physics_ids", [])),
                required_physics_descriptions=list(raw.get("required_physics_descriptions", [])),
                allowed_edims=list(raw.get("allowed_edims", [])),
                hide_reason=str(raw.get("hide_reason", "")),
                visibility_status=vis,
                context_requirements=list(raw.get("context_requirements", [])),
                licensed_sdims=list(raw.get("licensed_sdims", [])),
                license_requirements=dict(raw.get("license_requirements", {})),
                missing_licenses=list(raw.get("missing_licenses", [])),
                licensed=bool(raw.get("licensed", False)),
                area=str(xmeta.get("area", "")),
                shortname=str(xmeta.get("shortname", raw.get("default_tag", ""))),
                licenses=list(xmeta.get("licenses", [])),
                features=list(xmeta.get("features", [])),
                preconditions=raw.get("preconditions"),
            )
        )

    mp_items: list[MultiphysicsCouplingInfo] = []
    for raw in runtime.get("multiphysics_couplings", []):
        cid = str(raw.get("id", ""))
        xmeta = xml_mp.get(cid, {})
        linked = list(template_links.get(cid, []))
        sdims = list(raw.get("sdims", xmeta.get("sdims", [])))
        is_hidden = bool(raw.get("is_hidden", False))
        is_dep = bool(raw.get("is_deprecated", False))
        is_rep = bool(raw.get("is_replaced", False))
        is_dev = bool(raw.get("is_develop", False))
        vis = str(raw.get("visibility_status") or _compute_visibility(is_hidden, is_dep, is_rep, is_dev))
        merged_area = str(xmeta.get("area") or (linked[0].get("area", "") if linked else ""))
        merged_licenses = list(xmeta.get("licenses", []))
        if not merged_licenses and linked:
            merged_licenses = sorted({lic for t in linked for lic in t.get("licenses", [])})
        mp_items.append(
            MultiphysicsCouplingInfo(
                id=cid,
                descr=str(raw.get("descr") or xmeta.get("descr") or ""),
                default_tag=str(raw.get("default_tag") or ""),
                plugin=str(raw.get("plugin") or xmeta.get("plugin") or ""),
                sdims=sdims,
                sdim_unrestricted=bool(raw.get("sdim_unrestricted", len(sdims) == 0)),
                required_physics=list(raw.get("required_physics", [])),
                optional_physics=list(raw.get("optional_physics", [])),
                required_physics_descriptions=list(raw.get("required_physics_descriptions", [])),
                allowed_edims=list(raw.get("allowed_edims", [])),
                is_hidden=is_hidden,
                is_publicly_hidden=bool(raw.get("is_publicly_hidden", False)),
                is_hidden_in_wizard=bool(raw.get("is_hidden_in_wizard", False)),
                is_deprecated=is_dep,
                is_replaced=is_rep,
                is_develop=is_dev,
                is_singleton=bool(raw.get("is_singleton", False)),
                reference=str(raw.get("reference", "")),
                containing_physics_ids=list(raw.get("containing_physics_ids", [])),
                hide_reason=str(raw.get("hide_reason", "")),
                visibility_status=vis,
                context_requirements=list(raw.get("context_requirements", [])),
                licensed_sdims=list(raw.get("licensed_sdims", [])),
                license_requirements=dict(raw.get("license_requirements", {})),
                missing_licenses=list(raw.get("missing_licenses", [])),
                licensed=bool(raw.get("licensed", False)),
                area=merged_area,
                licenses=merged_licenses,
                wizard_templates=linked,
                preconditions=raw.get("preconditions"),
            )
        )

    counts = dict(runtime.get("counts", {}))
    counts.setdefault("physics_interfaces", len(phys_items))
    counts.setdefault("multiphysics_couplings", len(mp_items))
    counts["licensed_physics"] = sum(1 for p in phys_items if p.licensed)
    counts["licensed_couplings"] = sum(1 for c in mp_items if c.licensed)
    if xml_data:
        counts["physics_jars"] = len(xml_data.get("physics_jars", []))
        counts["multiphysics_templates"] = len(mp_templates)

    return ComsolCatalog(
        comsol_version=str(runtime.get("comsol_version", "")),
        source="runtime+xml" if xml_data else "runtime",
        licensed_products=list(runtime.get("licensed_products", [])),
        unlicensed_products=list(runtime.get("unlicensed_products", [])),
        plugin_jars=list(xml_data.get("physics_jars", [])) if xml_data else [],
        physics_interfaces=phys_items,
        multiphysics_couplings=mp_items,
        multiphysics_templates=mp_templates,
        physics_areas=list(xml_data.get("physics_areas", [])) if xml_data else [],
        counts=counts,
    )


def get_full_catalog(
    root: Path | None = None,
    *,
    check_licenses: bool = True,
    use_runtime: bool = True,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> ComsolCatalog:
    """Discover the complete COMSOL catalog including hidden, develop, deprecated, and replaced IDs."""
    return discover_comsol_catalog(
        root=root,
        include_hidden=True,
        include_deprecated=True,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
        profile=profile,
        bridge_mod=bridge_mod,
    )


def _compute_visibility(
    is_hidden: bool,
    is_deprecated: bool,
    is_replaced: bool,
    is_develop: bool,
) -> str:
    if is_deprecated:
        return "deprecated"
    if is_replaced:
        return "replaced"
    if is_develop:
        return "develop"
    if is_hidden:
        return "hidden"
    return "active"


def _matches_sdim(sdims: list[str], target_sdim: int) -> bool:
    return any(_sdim_to_int(token) == target_sdim for token in sdims)


def search_physics(
    catalog: ComsolCatalog,
    *,
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    licensed_only: bool = True,
) -> list[PhysicsInterfaceInfo]:
    """Filter physics interfaces in a discovered catalog by text, module, dimension, and license."""
    q = query.strip().lower()
    mod = module.strip().lower()
    matches: list[PhysicsInterfaceInfo] = []

    for item in catalog.physics_interfaces:
        if licensed_only and not item.licensed:
            continue
        if sdim is not None and not item.sdim_unrestricted:
            sdims_to_check = (
                item.licensed_sdims if (licensed_only and item.licensed_sdims) else item.sdims
            )
            if sdims_to_check and not _matches_sdim(sdims_to_check, sdim):
                continue
            if not sdims_to_check and item.sdims and not _matches_sdim(item.sdims, sdim):
                continue
        if mod:
            haystack_mod = " ".join([item.plugin, item.area, *item.licenses]).lower()
            if mod not in haystack_mod:
                continue
        if q:
            haystack = " ".join(
                [item.id, item.descr, item.default_tag, item.shortname, item.area, item.plugin]
            ).lower()
            if q not in haystack:
                continue
        matches.append(item)

    return matches


def search_couplings(
    catalog: ComsolCatalog,
    *,
    query: str = "",
    module: str = "",
    sdim: int | None = None,
    required_physics: str = "",
    physics_id: str = "",
    licensed_only: bool = True,
) -> list[MultiphysicsCouplingInfo]:
    """Filter multiphysics couplings in a discovered catalog."""
    q = query.strip().lower()
    mod = module.strip().lower()
    req = (required_physics or physics_id).strip().lower()
    matches: list[MultiphysicsCouplingInfo] = []

    for item in catalog.multiphysics_couplings:
        if licensed_only and not item.licensed:
            continue
        if sdim is not None and not item.sdim_unrestricted:
            sdims_to_check = (
                item.licensed_sdims if (licensed_only and item.licensed_sdims) else item.sdims
            )
            if sdims_to_check and not _matches_sdim(sdims_to_check, sdim):
                continue
            if not sdims_to_check and item.sdims and not _matches_sdim(item.sdims, sdim):
                continue
        if mod:
            haystack_mod = " ".join([item.plugin, item.area, *item.licenses]).lower()
            if mod not in haystack_mod:
                continue
        if req:
            phys_tokens = [
                str(p).lower() for p in (*item.required_physics, *item.optional_physics)
            ]
            if not any(req in tok for tok in phys_tokens):
                continue
        if q:
            haystack = " ".join(
                [
                    item.id,
                    item.descr,
                    item.default_tag,
                    item.area,
                    item.plugin,
                    *item.required_physics,
                ]
            ).lower()
            if q not in haystack:
                continue
        matches.append(item)

    return matches


# ---------------------------------------------------------------------------
# Precondition Evaluation & Deterministic Error Mapping
# ---------------------------------------------------------------------------


def _resolve_target_sdim_token(
    sdim: int | None, axisymmetric: bool
) -> tuple[str | None, PreconditionIssue | None]:
    if sdim is None:
        return None, None
    if sdim not in (0, 1, 2, 3):
        return None, PreconditionIssue(
            code="SDIM_MISMATCH",
            message=f"Spatial dimension must be 0, 1, 2, or 3; got {sdim!r}",
            remediation="Specify sdim in {0, 1, 2, 3}.",
        )
    if sdim == 0:
        if axisymmetric:
            return "ZEROD", PreconditionIssue(
                code="SDIM_MISMATCH",
                message="Axisymmetric mode is not valid for 0D components",
                remediation="Set axisymmetric=False for dim=0, or use dim=1 or dim=2.",
            )
        return "ZEROD", None
    if sdim == 1:
        return ("AXI1D" if axisymmetric else "ONED"), None
    if sdim == 2:
        return ("AXI2D" if axisymmetric else "TWOD"), None
    if axisymmetric:
        return "THREED", PreconditionIssue(
            code="SDIM_MISMATCH",
            message="Axisymmetric mode is not valid for 3D components",
            remediation="Set axisymmetric=False for dim=3, or use dim=1 or dim=2.",
        )
    return "THREED", None


def _build_warnings_from_item(
    item: PhysicsInterfaceInfo | MultiphysicsCouplingInfo,
) -> list[str]:
    warnings: list[str] = []
    if item.visibility_status == "unknown":
        warnings.append(
            "Visibility is unverified. Use inspect_interface with use_runtime=True. "
            "A catalog precondition check does not establish successful creation."
        )
    if item.is_deprecated:
        warnings.append("Interface is marked deprecated in COMSOL 6.4")
    if item.is_replaced:
        ref = getattr(item, "reference", "")
        warnings.append(
            f"Interface is marked replaced (ref: {ref})" if ref else "Interface is marked replaced"
        )
    if item.is_develop:
        warnings.append("Interface is marked develop")
        warnings.append(
            "Catalog and license checks do not verify native creation. "
            "Confirm the exact interface ID in an isolated model before using this development interface."
        )
    if item.is_hidden:
        warnings.append("Interface is hidden in Model Wizard")
    if getattr(item, "is_pde", False):
        warnings.append("Low-level PDE/ODE interface")
    return warnings


def _find_catalog_entry(
    catalog: ComsolCatalog,
    interface_id: str,
    kind: str,
) -> tuple[PhysicsInterfaceInfo | MultiphysicsCouplingInfo | None, str]:
    target = interface_id.strip()
    norm_kind = kind.strip().lower()
    search_physics = norm_kind not in ("couplings", "multiphysics", "multiphysics_coupling")
    search_couplings = norm_kind != "physics"

    if search_physics:
        for p in catalog.physics_interfaces:
            if p.id == target:
                return p, "physics"
    if search_couplings:
        for c in catalog.multiphysics_couplings:
            if c.id == target:
                return c, "multiphysics_coupling"
    return None, "unknown"


def _evaluate_entry_preconditions(
    entry: PhysicsInterfaceInfo | MultiphysicsCouplingInfo,
    resolved_kind: str,
    *,
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
) -> InterfacePreconditionReport:
    blocking: list[PreconditionIssue] = []
    warnings = _build_warnings_from_item(entry)

    target_sdim, axi_issue = _resolve_target_sdim_token(sdim, axisymmetric)
    if axi_issue is not None:
        blocking.append(axi_issue)

    supported_upper = {s.upper() for s in entry.sdims}
    if (
        axi_issue is None
        and target_sdim is not None
        and not entry.sdim_unrestricted
        and supported_upper
        and target_sdim not in supported_upper
    ):
        blocking.append(
            PreconditionIssue(
                code="SDIM_MISMATCH",
                message=(
                    f"Interface '{entry.id}' does not support requested dimension "
                    f"'{target_sdim}'; supported: {entry.sdims}"
                ),
                remediation=f"Use a component with supported spatial dimension: {entry.sdims}",
            )
        )

    effective_licensed = bool(entry.licensed)
    missing_licenses = list(entry.missing_licenses)
    if check_licenses:
        if (
            effective_licensed
            and target_sdim is not None
            and not entry.sdim_unrestricted
            and target_sdim in supported_upper
            and entry.licensed_sdims
            and target_sdim not in {s.upper() for s in entry.licensed_sdims}
        ):
            effective_licensed = False
        if not effective_licensed:
            if not missing_licenses and entry.licenses:
                missing_licenses = list(entry.licenses)
            blocking.append(
                PreconditionIssue(
                    code="LICENSE_MISSING",
                    message=(
                        f"Missing required COMSOL license(s) for '{entry.id}': {missing_licenses}"
                    ),
                    remediation=(
                        f"Enable a license satisfying: {entry.license_requirements or entry.licenses}"
                    ),
                )
            )
    else:
        effective_licensed = True

    req_physics = (
        list(entry.required_physics) if isinstance(entry, MultiphysicsCouplingInfo) else []
    )
    missing_physics: list[str] = []
    if (
        isinstance(entry, MultiphysicsCouplingInfo)
        and active_physics is not None
        and req_physics
    ):
        active_lower = {ap.strip().lower() for ap in active_physics if ap and ap.strip()}
        for rp in req_physics:
            rp_clean = rp.strip()
            if not rp_clean:
                continue
            rp_low = rp_clean.lower()
            rp_no_iface = rp_clean[:-9].lower() if rp_clean.endswith("Interface") else rp_low
            if rp_low not in active_lower and rp_no_iface not in active_lower:
                missing_physics.append(rp_clean)
        if missing_physics:
            blocking.append(
                PreconditionIssue(
                    code="REQUIRED_PHYSICS_MISSING",
                    message=(
                        f"Coupling '{entry.id}' requires host physics capabilities: "
                        f"{missing_physics} (active: {active_physics})"
                    ),
                    remediation=(
                        f"Add required physics interface(s) ({entry.required_physics_descriptions or req_physics}) first."
                    ),
                )
            )

    instantiable = (len(blocking) == 0) and (effective_licensed or not check_licenses)
    return InterfacePreconditionReport(
        interface_id=entry.id,
        kind=resolved_kind,
        visibility_status=entry.visibility_status,
        is_hidden=entry.is_hidden,
        is_hidden_in_wizard=entry.is_hidden_in_wizard,
        is_publicly_hidden=entry.is_publicly_hidden,
        is_develop=entry.is_develop,
        is_deprecated=entry.is_deprecated,
        is_replaced=entry.is_replaced,
        hide_reason=entry.hide_reason,
        licensed=effective_licensed,
        required_licenses=dict(entry.license_requirements),
        missing_licenses=missing_licenses,
        supported_sdims=list(entry.sdims),
        licensed_sdims=list(entry.licensed_sdims),
        sdim_unrestricted=entry.sdim_unrestricted,
        required_physics=req_physics,
        missing_physics=missing_physics,
        context_requirements=list(entry.context_requirements),
        allowed_edims=list(entry.allowed_edims),
        instantiable_locally=instantiable,
        warnings=warnings,
        blocking_reasons=blocking,
    )


def raise_for_preconditions(
    report: InterfacePreconditionReport | dict[str, Any],
    *,
    message: str | None = None,
    details: str = "",
) -> None:
    """Raise the deterministic ComsolError subclass for a blocked precondition report."""
    extra_facts: dict[str, Any] = {}
    if isinstance(report, InterfacePreconditionReport):
        rep = report
    else:
        canonical_fields = set(InterfacePreconditionReport.model_fields.keys())
        canonical_data = {k: v for k, v in report.items() if k in canonical_fields}
        extra_facts = {k: v for k, v in report.items() if k not in canonical_fields}
        rep = InterfacePreconditionReport.model_validate(canonical_data)
    payload = {**rep.model_dump(mode="json"), **extra_facts}
    if not rep.blocking_reasons:
        if rep.instantiable_locally:
            return
        raise ApiUnsupportedError(
            message or f"Interface '{rep.interface_id}' is not instantiable locally",
            details=details,
            preconditions=payload,
        )

    codes = {issue.code: issue for issue in rep.blocking_reasons}
    if "UNKNOWN_INTERFACE" in codes:
        issue = codes["UNKNOWN_INTERFACE"]
        raise NodeNotFoundError(
            message or issue.message,
            details=details,
            preconditions=payload,
        )
    if "LICENSE_MISSING" in codes:
        issue = codes["LICENSE_MISSING"]
        raise ApiUnsupportedError(
            message or issue.message,
            details=details,
            preconditions=payload,
        )
    if "SDIM_MISMATCH" in codes:
        issue = codes["SDIM_MISMATCH"]
        raise ApiUnsupportedError(
            message or issue.message,
            details=details,
            preconditions=payload,
        )
    if "REQUIRED_PHYSICS_MISSING" in codes:
        issue = codes["REQUIRED_PHYSICS_MISSING"]
        raise InvalidParameterError(
            message or issue.message,
            details=details,
            preconditions=payload,
        )
    if "CONTEXT_RESTRICTED" in codes:
        issue = codes["CONTEXT_RESTRICTED"]
        raise ApiUnsupportedError(
            message or issue.message,
            details=details,
            preconditions=payload,
        )
    first = rep.blocking_reasons[0]
    raise ApiUnsupportedError(
        message or first.message,
        details=details,
        preconditions=payload,
    )


def check_interface_preconditions(
    interface_id: str,
    *,
    kind: str = "auto",
    catalog: ComsolCatalog | None = None,
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    raise_on_blocked: bool = False,
    root: Path | None = None,
    use_runtime: bool = True,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> InterfacePreconditionReport:
    """Evaluate license, dimension, host-physics, and context preconditions for an interface."""
    if not isinstance(interface_id, str) or not interface_id.strip():
        raise InvalidParameterError("interface_id must be a non-empty string")

    if catalog is None and use_runtime:
        bridge = bridge_mod
        if bridge is None:
            from hydro_disturb_bench.comsol_java import bridge as bridge
        try:
            raw = bridge.inspect_interface_command(
                interface_id,
                kind=kind,
                sdim=sdim,
                axisymmetric=axisymmetric,
                active_physics=active_physics,
                check_licenses=check_licenses,
                root=root,
                timeout_sec=timeout_sec,
                process_runner=process_runner,
            )
            if isinstance(raw.get("preconditions"), dict):
                report = InterfacePreconditionReport.model_validate(raw["preconditions"])
                if raise_on_blocked and report.blocking_reasons:
                    raise_for_preconditions(report)
                return report
        except NodeNotFoundError as exc:
            if isinstance(exc.preconditions, dict):
                report = InterfacePreconditionReport.model_validate(exc.preconditions)
                if raise_on_blocked:
                    raise_for_preconditions(report, details=exc.details)
                return report
            raise

    resolved_catalog = catalog
    if resolved_catalog is None:
        resolved_catalog = get_full_catalog(
            root=root,
            check_licenses=check_licenses,
            use_runtime=False,
            timeout_sec=timeout_sec,
            process_runner=process_runner,
            profile=profile,
            bridge_mod=bridge_mod,
        )

    entry, resolved_kind = _find_catalog_entry(resolved_catalog, interface_id, kind)
    if entry is None:
        report = InterfacePreconditionReport(
            interface_id=interface_id.strip(),
            kind="unknown",
            visibility_status="unknown",
            instantiable_locally=False,
            blocking_reasons=[
                PreconditionIssue(
                    code="UNKNOWN_INTERFACE",
                    message=f"Interface '{interface_id.strip()}' was not found in COMSOL catalog",
                    remediation="Use get_full_catalog() to list all 463 physics and 180 coupling IDs.",
                )
            ],
        )
        if raise_on_blocked:
            raise_for_preconditions(report)
        return report

    report = _evaluate_entry_preconditions(
        entry,
        resolved_kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
    )
    if raise_on_blocked and (report.blocking_reasons or not report.instantiable_locally):
        raise_for_preconditions(report)
    return report


def get_interface_spec(
    interface_id: str,
    *,
    kind: str = "auto",
    catalog: ComsolCatalog | None = None,
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    use_runtime: bool = True,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> dict[str, Any]:
    """Retrieve complete interface metadata and precondition evaluation report."""
    if not isinstance(interface_id, str) or not interface_id.strip():
        raise InvalidParameterError("interface_id must be a non-empty string")

    if catalog is None and use_runtime:
        if bridge_mod is None:
            raise ComsolConnectionError("Runtime interface inspection requires a COMSOL bridge adapter")
        raw = bridge_mod.inspect_interface_command(
            interface_id,
            kind=kind,
            sdim=sdim,
            axisymmetric=axisymmetric,
            active_physics=active_physics,
            check_licenses=check_licenses,
            root=root,
            timeout_sec=timeout_sec,
            process_runner=process_runner,
            profile=profile,
            bridge_mod=bridge_mod,
        )
        if isinstance(raw.get("preconditions"), dict):
            xml_data = _try_parse_xml(root, profile=profile, bridge_mod=bridge_mod)
            if xml_data:
                if raw.get("kind") == "physics":
                    xmeta = xml_data.get("physics", {}).get(raw.get("id", ""), {})
                    if xmeta:
                        raw.setdefault("area", xmeta.get("area", ""))
                        if not raw.get("features"):
                            raw["features"] = list(xmeta.get("features", []))
                else:
                    _, links = _build_template_crosslinks(xml_data.get("multiphysics", {}))
                    raw.setdefault("wizard_templates", list(links.get(raw.get("id", ""), [])))
            return raw

    resolved_catalog = catalog
    if resolved_catalog is None:
        resolved_catalog = get_full_catalog(
            root=root,
            check_licenses=check_licenses,
            use_runtime=False,
            timeout_sec=timeout_sec,
            process_runner=process_runner,
            profile=profile,
            bridge_mod=bridge_mod,
        )

    entry, resolved_kind = _find_catalog_entry(resolved_catalog, interface_id, kind)
    if entry is None:
        report = check_interface_preconditions(
            interface_id,
            kind=kind,
            catalog=resolved_catalog,
            sdim=sdim,
            axisymmetric=axisymmetric,
            active_physics=active_physics,
            check_licenses=check_licenses,
            raise_on_blocked=False,
        )
        raise NodeNotFoundError(
            f"Interface '{interface_id.strip()}' not found in COMSOL {profile.version} catalog",
            preconditions=report.model_dump(mode="json"),
        )

    report = _evaluate_entry_preconditions(
        entry,
        resolved_kind,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
    )
    out = entry.model_dump(mode="json")
    out["status"] = "SUCCESS"
    out["operation"] = "inspect_interface"
    out["kind"] = resolved_kind
    out["preconditions"] = report.model_dump(mode="json")
    return out


def get_api_manifest(
    root: Path | None = None,
    *,
    subsystem: str = "",
    include_catalog_ids: bool = True,
    check_licenses: bool = True,
    use_runtime: bool = True,
    catalog: ComsolCatalog | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    bridge_mod: Any = None,
) -> ModelApiManifest:
    """Return the unified Model API subsystem manifest and full physics/coupling ID roster."""
    subsystems = get_subsystem_manifest(subsystem, profile=profile)
    resolved_catalog = catalog
    if resolved_catalog is None:
        resolved_catalog = get_full_catalog(
            root=root,
            check_licenses=check_licenses,
            use_runtime=use_runtime,
            timeout_sec=timeout_sec,
            process_runner=process_runner,
            profile=profile,
            bridge_mod=bridge_mod,
        )
    physics_ids = [p.id for p in resolved_catalog.physics_interfaces]
    coupling_ids = [c.id for c in resolved_catalog.multiphysics_couplings]
    extra: dict[str, Any] = {}
    if profile.version == "5.5":
        extra["unsupported_in_55"] = get_unsupported_summary(profile)
    elif profile.version == "6.0":
        extra["unsupported_in_60"] = get_unsupported_summary(profile)
    return ModelApiManifest(
        subsystems=subsystems,
        subsystem_count=len(subsystems),
        physics_count=len(physics_ids),
        coupling_count=len(coupling_ids),
        template_count=len(resolved_catalog.multiphysics_templates),
        physics_ids=physics_ids if include_catalog_ids else [],
        coupling_ids=coupling_ids if include_catalog_ids else [],
        comsol_version=resolved_catalog.comsol_version,
        source=resolved_catalog.source,
        **extra,
    )
