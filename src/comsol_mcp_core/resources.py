"""Shared MCP Resources and Prompt Template builders for COMSOL Multiphysics."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import unquote

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ComsolConnectionError
from .safety import (
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_INVALID_PARAMETER,
    ERR_MODEL_NOT_FOUND,
    ERR_MODEL_VALIDATION_FAILED,
    downsample_payload,
    exception_to_error_response,
    format_error,
)
from .tools_catalog import _license_metadata


def resource_json(payload: dict[str, Any]) -> str:
    """Compact JSON cannot add whitespace beyond what downsample_payload measured."""
    return json.dumps(
        downsample_payload(payload), ensure_ascii=False, separators=(",", ":"), default=str
    )


def get_environment_resource_impl(inspect_env_fn: Callable[..., dict[str, Any]]) -> str:
    info = inspect_env_fn(use_runtime=False)
    return resource_json(info)


def get_catalog_resource_impl(discover_catalog_fn: Callable[..., dict[str, Any]]) -> str:
    catalog = discover_catalog_fn(use_runtime=False, limit=100)
    return resource_json(catalog)


def get_api_manifest_resource_impl(get_api_manifest_fn: Callable[..., dict[str, Any]]) -> str:
    manifest = get_api_manifest_fn(include_catalog_ids=False, use_runtime=False)
    return resource_json(manifest)


def get_full_catalog_resource_impl(
    discover_comsol_catalog_fn: Callable[..., Any],
    *,
    license_metadata_fn: Callable[[bool], dict[str, Any]] | None = None,
) -> str:
    try:
        catalog = discover_comsol_catalog_fn(
            include_hidden=True,
            include_deprecated=True,
            check_licenses=True,
            use_runtime=True,
        )
        checked = catalog.source != "xml_offline"
    except ComsolConnectionError:
        checked = False
        try:
            catalog = discover_comsol_catalog_fn(
                include_hidden=True,
                include_deprecated=True,
                check_licenses=False,
                use_runtime=False,
            )
        except Exception as exc:
            return resource_json(exception_to_error_response(exc))
    except Exception as exc:
        return resource_json(exception_to_error_response(exc))

    phys_tuples = [
        [
            p.id,
            int(checked and p.licensed),
            int(bool(p.is_hidden)),
            int(bool(p.is_deprecated)),
            int(bool(p.is_replaced)),
        ]
        for p in catalog.physics_interfaces
    ]
    mp_tuples = [
        [
            c.id,
            int(checked and c.licensed),
            int(bool(c.is_hidden)),
            int(bool(c.is_deprecated)),
            int(bool(c.is_replaced)),
        ]
        for c in catalog.multiphysics_couplings
    ]
    lic_meta = _license_metadata(checked) if license_metadata_fn is None else license_metadata_fn(checked)
    payload: dict[str, Any] = {
        "status": "SUCCESS",
        "operation": "full_catalog_resource",
        **lic_meta,
        "comsol_version": catalog.comsol_version,
        "source": catalog.source,
        "fields": ["id", "licensed", "is_hidden", "is_deprecated", "is_replaced"],
        "counts": {
            "physics_interfaces": len(phys_tuples),
            "multiphysics_couplings": len(mp_tuples),
        },
        "physics_interfaces": phys_tuples,
        "multiphysics_couplings": mp_tuples,
    }
    return resource_json(payload)


def get_interface_resource_impl(
    interface_id: str,
    inspect_interface_fn: Callable[..., dict[str, Any]],
) -> str:
    decoded = unquote(str(interface_id or "")).strip()
    if not decoded or "\x00" in decoded:
        return resource_json(format_error(ERR_INVALID_PARAMETER, "interface_id cannot be empty"))
    info = inspect_interface_fn(decoded, use_runtime=True)
    if (
        info.get("status") == "ERROR"
        and info.get("error_code") == ERR_COMSOL_CONNECTION_FAILED
    ):
        info = inspect_interface_fn(decoded, use_runtime=False)
    return resource_json(info)


def get_model_resource_impl(
    path: str,
    inspect_model_fn: Callable[[str], dict[str, Any]],
) -> str:
    decoded = unquote(str(path or "")).strip()
    if not decoded or "\x00" in decoded:
        return resource_json(format_error(ERR_MODEL_VALIDATION_FAILED, "Invalid model resource path"))

    win_parts = PureWindowsPath(decoded).parts
    posix_parts = PurePosixPath(decoded).parts
    slash_parts = decoded.replace("\\", "/").split("/")
    has_traversal = (
        ".." in win_parts
        or ".." in posix_parts
        or ".." in slash_parts
        or any(
            part == ".." or part.endswith(":..") or part.startswith("..:")
            for part in slash_parts
        )
    )
    if has_traversal:
        return resource_json(
            format_error(
                ERR_MODEL_VALIDATION_FAILED,
                f"Path traversal ('..') is forbidden in model resource URI: {decoded}",
            )
        )

    p = Path(decoded)
    if p.suffix.lower() != ".mph":
        return resource_json(
            format_error(
                ERR_MODEL_VALIDATION_FAILED,
                f"Model resource path must target a .mph file: {decoded}",
            )
        )
    if not p.is_file():
        return resource_json(format_error(ERR_MODEL_NOT_FOUND, f"Model file not found: {p}"))

    info = inspect_model_fn(str(p))
    return resource_json(info)


def build_sop_workflow_prompt(
    physics_domain: str = "general",
    problem_summary: str = "",
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    """Generate the standard 6-stage multiphysics COMSOL modeling SOP prompt."""
    version_label = (
        f"COMSOL Multiphysics {profile.version}"
        if profile.version != "6.4"
        else "COMSOL Multiphysics"
    )
    compiler_note = (
        "Eclipse JDT (`org.eclipse.jdt.core`) `-1.7` strict Java 7 compiler"
        if profile.version == "5.5"
        else ("OpenJDK 11 `javac` compiler" if profile.version == "6.0" else "COMSOL toolchain")
    )
    compat_section = ""
    if profile.version == "5.5":
        compat_section = """
5. COMSOL 5.5 Compatibility & Java 7 Escape Hatch:
   - COMSOL 5.5 does NOT support `thermodynamics`, `external_interfaces`, `envmap`, `colorTable`, `configuration`, `Model.{title,description,excludeComputedDataInMph}`, `View.clip`, `TableFeature.addRows`, `ReportFeature` templates, `Ode.field`, `GeomExport.setType`, nested multiphysics features, `lockMesh`, or 9 `Pair` properties (`elementwise`, `extTol`, etc.) — calling them fails closed with `API_UNSUPPORTED`.
   - Use `export_to_java` to inspect native COMSOL 5.5 Java API code.
   - Use `execute_java` only for specialized API features not covered by declarative workflow actions. Snippets MUST use strict Java 7 syntax (`-1.7` — NO `var`, NO lambdas `->`, NO streams, NO `Selection.entities()`, NO `System.exit`).
"""
    elif profile.version == "6.0":
        compat_section = """
5. COMSOL 6.0 Compatibility & Java 11 Escape Hatch:
   - COMSOL 6.0 supports all 28 Model API lifecycle subsystems including `thermodynamics`, `external_interfaces`, `Model.{title,description,excludeComputedDataInMph}`, `View.clip`, `TableFeature.addRows`, `ReportFeature` templates, and `Pair.elementwise`; 6.4-only APIs (`envmap`, `colorTable`, `configuration`, `lockMesh`, nested multiphysics features, `Ode.field`, `GeomExport.setType`, and 8 `Pair` contact properties) fail closed with `API_UNSUPPORTED`.
   - Use `export_to_java` to inspect the native COMSOL Java API code of any `.mph` model.
   - Use `execute_java` only for specialized API features not covered by declarative workflow actions. Snippets compile with OpenJDK 11 `javac` (UTF-8 without BOM; never call `System.exit` and do not assume `hasTag()`).
"""
    else:
        compat_section = """
5. Reverse-Engineering & Escape Hatch:
   - Use `export_to_java` to inspect the native COMSOL Java API code of any `.mph` model.
   - Use `execute_java` only for specialized API features not covered by declarative workflow actions (never call `System.exit`).
"""

    sop = f"""You are an expert multiphysics simulation agent operating {version_label} via MCP.
Follow this strict 6-stage Golden Loop and safety protocol:

1. Environment & Catalog Discovery (Never Guess IDs):
   - Call `inspect_environment` to verify the installed COMSOL {profile.version if profile.version != '6.4' else 'version'}, licensed modules, {compiler_note}, and safety guardrails.
   - Call `search_physics` and `search_couplings` (or `discover_catalog`) to retrieve exact COMSOL physics IDs (e.g., `HeatTransfer`, `SolidMechanics`, `Electrostatics`, `LaminarFlow`) and coupling IDs verified for your license and spatial dimension (`sdim`).
   - Always verify coupling requirements and compatibility via `inspect_interface` before applying multiphysics couplings.

2. Copy-on-Write & Atomic Persistence Safety:
   - NEVER pass `output_model == source_model`. Every mutating operation reads `source_model` in read-only mode, mutates an isolated staging copy, verifies input SHA-256 immutability, and atomically replaces `output_model` only when `allow_overwrite=True`.

3. Canonical 6-Stage Golden Loop:
   - Stage 1 (`create_model` / `set_parameters`): Initialize `.mph` geometry dimension (`dim=0..3`) and global scalar parameters with explicit `[unit]` suffixes.
   - Stage 2 (`apply_geometry`): Build CAD primitives/booleans/imports and run geometry build (`finalize`).
   - Stage 3 (`apply_material`): Create materials, link domain/boundary selections, and assign physical properties (`density`, `heatcapacity`, etc.).
   - Stage 4 (`apply_physics`): Instantiate verified physics interfaces and multiphysics couplings, configure BCs/loads/initial values, and verify node tags via `inspect_model`.
   - Stage 5 (`apply_mesh`): Configure size controls, `FreeTri`/`FreeTet`/`Map`/`Sweep`/`BndLayer`, and run mesh build; check `min_quality` and element counts.
   - Stage 6 (`create_and_run_study`): Create `Stationary`/`Transient`/`Frequency`/`Eigenfrequency` steps, set solver tolerances (`rtol <= 5e-4`, BDF `maxstep` for transient CFD), and solve under the cross-process COMSOL {profile.version if profile.version != '6.4' else 'license'} solver lock.

4. Verification & Post-Processing:
   - Run `evaluate_results` for quantitative derived quantities (`IntSurface`, `AvVolume`, `MaxDomain`, `GlobalEval`, etc.) and `export_image` (isolated software renderer `3drend=sw`) for visual inspection.
{compat_section.rstrip()}
"""
    header = f"Target physics domain: {physics_domain.strip() or 'general'}."
    if problem_summary and problem_summary.strip():
        header += f" Problem summary: {problem_summary.strip()}."
    return f"{header}\n\n{sop}"


__all__ = [
    "build_sop_workflow_prompt",
    "get_api_manifest_resource_impl",
    "get_catalog_resource_impl",
    "get_environment_resource_impl",
    "get_full_catalog_resource_impl",
    "get_interface_resource_impl",
    "get_model_resource_impl",
    "resource_json",
]
