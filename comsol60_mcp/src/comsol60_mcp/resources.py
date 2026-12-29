"""MCP Resources and Prompt Templates for COMSOL Multiphysics 6.0."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote

from . import tools_catalog as _tools_catalog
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
from .tools_catalog import discover_catalog, inspect_environment
from .tools_workflow import inspect_model


def _resource_json(payload: dict[str, object]) -> str:
    """Compact JSON cannot add whitespace beyond what downsample_payload measured."""
    return json.dumps(
        downsample_payload(payload), ensure_ascii=False, separators=(",", ":"), default=str
    )


def get_environment_resource() -> str:
    """Read local COMSOL 6.0 installation, plugin JARs, and safety contract status."""
    info = inspect_environment(use_runtime=False)
    return _resource_json(info)


def get_catalog_resource() -> str:
    """Read a context-bounded summary of installed COMSOL 6.0 physics and coupling IDs."""
    catalog = discover_catalog(use_runtime=False, limit=100)
    return _resource_json(catalog)


def get_api_manifest_resource() -> str:
    """Read the canonical COMSOL 6.0 Model API subsystem manifest (< 50 KB)."""
    manifest = _tools_catalog.get_api_manifest(include_catalog_ids=False, use_runtime=False)
    return _resource_json(manifest)


def get_full_catalog_resource() -> str:
    """Read ultra-compact [id, licensed, is_hidden, is_deprecated, is_replaced] tuples (< 25 KB)."""
    try:
        catalog = _tools_catalog.discover_comsol_catalog(
            include_hidden=True,
            include_deprecated=True,
            check_licenses=True,
            use_runtime=True,
        )
        checked = catalog.source != "xml_offline"
    except ComsolConnectionError:
        checked = False
        try:
            catalog = _tools_catalog.discover_comsol_catalog(
                include_hidden=True,
                include_deprecated=True,
                check_licenses=False,
                use_runtime=False,
            )
        except Exception as exc:
            return _resource_json(exception_to_error_response(exc))
    except Exception as exc:
        return _resource_json(exception_to_error_response(exc))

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
    payload: dict[str, object] = {
        "status": "SUCCESS",
        "operation": "full_catalog_resource",
        **_tools_catalog._license_metadata(checked),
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
    return _resource_json(payload)


def get_interface_resource(interface_id: str) -> str:
    """Read complete metadata and precondition diagnostics for a single physics or coupling ID."""
    decoded = unquote(str(interface_id or "")).strip()
    if not decoded or "\x00" in decoded:
        err = format_error(ERR_INVALID_PARAMETER, "interface_id cannot be empty")
        return _resource_json(err)
    info = _tools_catalog.inspect_interface(decoded, use_runtime=True)
    if (
        info.get("status") == "ERROR"
        and info.get("error_code") == ERR_COMSOL_CONNECTION_FAILED
    ):
        info = _tools_catalog.inspect_interface(decoded, use_runtime=False)
    return _resource_json(info)


def get_model_resource(path: str) -> str:
    """Read a COMSOL 6.0 .mph model hierarchy safely as a read-only JSON resource."""
    decoded = unquote(str(path or "")).strip()
    if not decoded or "\x00" in decoded:
        err = format_error(ERR_MODEL_VALIDATION_FAILED, "Invalid model resource path")
        return _resource_json(err)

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
        err = format_error(
            ERR_MODEL_VALIDATION_FAILED,
            f"Path traversal ('..') is forbidden in model resource URI: {decoded}",
        )
        return _resource_json(err)

    p = Path(decoded)
    if p.suffix.lower() != ".mph":
        err = format_error(
            ERR_MODEL_VALIDATION_FAILED,
            f"Model resource path must target a .mph file: {decoded}",
        )
        return _resource_json(err)
    if not p.is_file():
        err = format_error(ERR_MODEL_NOT_FOUND, f"Model file not found: {p}")
        return _resource_json(err)

    info = inspect_model(str(p))
    return _resource_json(info)


SOP_MULTIPHYSICS_WORKFLOW = """You are an expert multiphysics simulation agent operating COMSOL Multiphysics 6.0 via MCP.
Follow this strict 6-stage Golden Loop and safety protocol:

1. Environment & Catalog Discovery (Never Guess IDs):
   - Call `inspect_environment` to verify the installed COMSOL 6.0 build, licensed modules, OpenJDK 11 `javac` compiler, and safety guardrails.
   - Call `search_physics` and `search_couplings` (or `discover_catalog`) to retrieve exact COMSOL physics IDs (e.g., `HeatTransfer`, `SolidMechanics`, `Electrostatics`, `LaminarFlow`) and coupling IDs verified for your license and spatial dimension (`sdim`).

2. Introspection-First & Copy-on-Write (CoW):
   - When modifying an existing `.mph` model, ALWAYS call `inspect_model` and `inspect_node` first to discover exact component, geometry, physics, mesh, and study tags.
   - NEVER overwrite a baseline `.mph` file in place. Always supply a distinct `output_model` path (e.g., inside `runs/<task_id>/`). Pre/post SHA-256 hashes are automatically verified.

3. 6-Stage Modeling Construction (Incremental or Declarative `run_workflow`):
   - Stage 1 (`create_model` / `apply_geometry`): Build 1D/2D/3D primitives, Boolean ops, named selections (`Explicit`, `Box`, `Ball`, `Cylinder`), and run geometry build.
   - Stage 2 (`set_parameters`): Define typed physical expressions with explicit units (e.g., `1.2[m/s]`, `300[K]`).
   - Stage 3 (`apply_material`): Create materials, assign domain selections, and set `propertyGroup("def")` or named constitutive groups.
   - Stage 4 (`apply_physics`): Instantiate exact physics interfaces (`physics_id`), configure domain/boundary features (`entity_dim` + `selection`), and add multiphysics couplings (`multiphysics_list`).
   - Stage 5 (`apply_mesh`): Configure size controls, `FreeTri`/`FreeTet`/`Map`/`Sweep`/`BndLayer`, and run mesh build; check `min_quality` and element counts.
   - Stage 6 (`create_and_run_study`): Create `Stationary`/`Transient`/`Frequency`/`Eigenfrequency` steps, set solver tolerances (`rtol <= 5e-4`, BDF `maxstep` for transient CFD), and solve under the cross-process COMSOL 6.0 solver lock.

4. Postprocessing & Context-Window Discipline:
   - Use `evaluate_results` for scalar KPIs (`IntSurface`, `IntVolume`, `AvSurface`, `MaxSurface`, `MinSurface`, `EvalGlobal`, `EvalPoint`) and summary metrics.
   - Use `export_image` (NOT `run_workflow`) to render 2D/3D `PlotGroup` visualizations to `.png` via the isolated software OpenGL renderer.

5. COMSOL 6.0 Compatibility & Java 11 Escape Hatch:
   - COMSOL 6.0 supports all 28 Model API lifecycle subsystems including `thermodynamics`, `external_interfaces`, `Model.{title,description,excludeComputedDataInMph}`, `View.clip`, `TableFeature.addRows`, `ReportFeature` templates, and `Pair.elementwise`; 6.4-only APIs (`envmap`, `colorTable`, `configuration`, `lockMesh`, nested multiphysics features, `Ode.field`, `GeomExport.setType`, and 8 `Pair` contact properties) fail closed with `API_UNSUPPORTED`.
   - Use `export_to_java` to inspect the native COMSOL Java API code of any `.mph` model.
   - Use `execute_java` only for specialized API features not covered by declarative workflow actions. Snippets compile with OpenJDK 11 `javac` (UTF-8 without BOM; never call `System.exit` and do not assume `hasTag()`).
"""


def multiphysics_workflow_sop(
    physics_domain: str = "general",
    objective: str = "",
) -> str:
    """Generate the standard 6-stage multiphysics COMSOL 6.0 modeling SOP prompt."""
    header = f"Target physics domain: {physics_domain.strip() or 'general'}."
    if objective.strip():
        header += f"\nSimulation objective: {objective.strip()}"
    return f"{header}\n\n{SOP_MULTIPHYSICS_WORKFLOW}"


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
