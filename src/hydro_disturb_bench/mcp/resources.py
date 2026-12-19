"""MCP Resources and Prompt Templates for COMSOL Multiphysics."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote

from ..comsol_java.errors import ComsolConnectionError
from . import tools_catalog as _tools_catalog
from .safety import (
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_INVALID_PARAMETER,
    ERR_MODEL_NOT_FOUND,
    ERR_MODEL_VALIDATION_FAILED,
    MAX_MCP_PAYLOAD_BYTES,
    downsample_payload,
    exception_to_error_response,
    format_error,
    measure_json_bytes,
)
from .tools_catalog import discover_catalog, inspect_environment
from .tools_workflow import inspect_model


def get_environment_resource() -> str:
    """Read local COMSOL installation, plugin JARs, and safety contract status."""
    info = inspect_environment(use_runtime=False)
    return json.dumps(downsample_payload(info), indent=2, ensure_ascii=False)


def get_catalog_resource() -> str:
    """Read a context-bounded summary of installed COMSOL physics and coupling IDs."""
    catalog = discover_catalog(use_runtime=False, limit=100)
    return json.dumps(downsample_payload(catalog), indent=2, ensure_ascii=False)


def get_api_manifest_resource() -> str:
    """Read the canonical COMSOL Model API subsystem manifest (< 50 KB)."""
    manifest = _tools_catalog.get_api_manifest(include_catalog_ids=False, use_runtime=False)
    return json.dumps(downsample_payload(manifest), indent=2, ensure_ascii=False)


def get_full_catalog_resource() -> str:
    """Read ultra-compact [id, licensed, is_hidden, is_deprecated, is_replaced] tuples for all interfaces (< 25 KB)."""
    try:
        catalog = _tools_catalog.discover_comsol_catalog(
            include_hidden=True,
            include_deprecated=True,
            check_licenses=True,
            use_runtime=True,
        )
    except ComsolConnectionError:
        try:
            catalog = _tools_catalog.discover_comsol_catalog(
                include_hidden=True,
                include_deprecated=True,
                check_licenses=False,
                use_runtime=False,
            )
        except Exception as exc:
            return json.dumps(
                exception_to_error_response(exc), separators=(",", ":"), ensure_ascii=False
            )
    except Exception as exc:
        return json.dumps(
            exception_to_error_response(exc), separators=(",", ":"), ensure_ascii=False
        )

    phys_tuples = [
        [
            p.id,
            int(bool(p.licensed)),
            int(bool(p.is_hidden)),
            int(bool(p.is_deprecated)),
            int(bool(p.is_replaced)),
        ]
        for p in catalog.physics_interfaces
    ]
    mp_tuples = [
        [
            c.id,
            int(bool(c.licensed)),
            int(bool(c.is_hidden)),
            int(bool(c.is_deprecated)),
            int(bool(c.is_replaced)),
        ]
        for c in catalog.multiphysics_couplings
    ]
    payload: dict[str, object] = {
        "status": "SUCCESS",
        "operation": "full_catalog_resource",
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
    if measure_json_bytes(payload) > MAX_MCP_PAYLOAD_BYTES:
        payload = downsample_payload(payload)
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def get_interface_resource(interface_id: str) -> str:
    """Read complete metadata and precondition diagnostics for a single physics or coupling ID."""
    decoded = unquote(str(interface_id or "")).strip()
    if not decoded or "\x00" in decoded:
        err = format_error(ERR_INVALID_PARAMETER, "interface_id cannot be empty")
        return json.dumps(err, indent=2, ensure_ascii=False)
    info = _tools_catalog.inspect_interface(decoded, use_runtime=True)
    if (
        info.get("status") == "ERROR"
        and info.get("error_code") == ERR_COMSOL_CONNECTION_FAILED
    ):
        info = _tools_catalog.inspect_interface(decoded, use_runtime=False)
    return json.dumps(downsample_payload(info), indent=2, ensure_ascii=False)


def get_model_resource(path: str) -> str:
    """Read a COMSOL .mph model hierarchy safely as a read-only JSON resource."""
    decoded = unquote(str(path or "")).strip()
    if not decoded or "\x00" in decoded:
        err = format_error(ERR_MODEL_VALIDATION_FAILED, "Invalid model resource path")
        return json.dumps(err, indent=2, ensure_ascii=False)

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
        return json.dumps(err, indent=2, ensure_ascii=False)

    p = Path(decoded)
    if p.suffix.lower() != ".mph":
        err = format_error(
            ERR_MODEL_VALIDATION_FAILED,
            f"Model resource path must target a .mph file: {decoded}",
        )
        return json.dumps(err, indent=2, ensure_ascii=False)
    if not p.is_file():
        err = format_error(ERR_MODEL_NOT_FOUND, f"Model file not found: {p}")
        return json.dumps(err, indent=2, ensure_ascii=False)

    info = inspect_model(str(p))
    return json.dumps(downsample_payload(info), indent=2, ensure_ascii=False)


SOP_MULTIPHYSICS_WORKFLOW = """You are an expert multiphysics simulation agent operating COMSOL Multiphysics via MCP.
Follow this strict 6-stage Golden Loop and safety protocol:

1. Environment & Catalog Discovery (Never Guess IDs):
   - Call `inspect_environment` to verify the installed COMSOL version, licensed modules, and safety guardrails.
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
   - Stage 6 (`create_and_run_study`): Create `Stationary`/`Transient`/`Frequency`/`Eigenfrequency` steps, set solver tolerances (`rtol <= 5e-4`, BDF `maxstep` for transient CFD), and solve under the cross-process COMSOL license lock.

4. Postprocessing & Context-Window Discipline:
   - Use `evaluate_results` for scalar KPIs (`IntSurface`, `IntVolume`, `AvSurface`, `MaxSurface`, `MinSurface`, `EvalGlobal`, `EvalPoint`) and summary metrics.
   - Use `export_image` (NOT `run_workflow`) to render 2D/3D `PlotGroup` visualizations to `.png` via the isolated software OpenGL renderer.

5. Reverse-Engineering & Escape Hatch:
   - Use `export_to_java` to inspect the native COMSOL Java API code of any `.mph` model.
   - Use `execute_java` only for specialized API features not covered by declarative workflow actions (never call `System.exit`).
"""


def multiphysics_workflow_sop(
    physics_domain: str = "general",
    objective: str = "",
) -> str:
    """Generate the standard 6-stage multiphysics COMSOL modeling SOP prompt."""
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
